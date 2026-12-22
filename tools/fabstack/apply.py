"""Apply a fab stackup + design rules to an existing KiCad project.

Changes these files next to the .kicad_pro, after backing them up to
``<name>-backups/fabstack-<time>/`` (KiCad's own, git-ignored backup folder):

* ``.kicad_pcb``  - the board stackup and board thickness (copper layer count must already match)
* ``.kicad_pro``  - the DRC limits, track/via presets (merged), missing netclasses, hole-to-hole severity,
                    the FAB text variable
* ``.kicad_dru``  - the fab's rules (names starting with its prefix, e.g. ``JLC``) replaced; your own rules kept
* ``<fab>-order.kicad_jobset`` - the one-click order files (replaced)
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from .data import REPO_ROOT, Data, Options, Stackup, rules_for
from .generate import (BUS_ALIASES, board_path, board_thickness, describe, dru_text, netclasses_for, project_dict,
                       stackup_sexpr, text_variables)
from .jobset import file_name as jobset_file_name
from .jobset import jobset_text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fablib import sexpr  # noqa: E402


class ApplyError(Exception):
    pass


def copper_layer_count(root: sexpr.SList) -> int:
    layers = root.first("layers")
    if layers is None:
        return 0
    return sum(1 for n in layers.lists() if len(n.items) > 1 and sexpr.unquote(n.items[1].text).endswith(".Cu"))


def _user_dru_rules(path: Path, prefix: str) -> list[str]:
    """Rules in an existing .kicad_dru that fabstack did not write (names not starting with the fab's prefix)."""
    if not path.exists():
        return []
    text = "\n".join(ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#"))
    try:
        doc = sexpr.parse(text)
    except ValueError as e:
        raise ApplyError(f"{path.name} could not be read ({e}); fix it or move it away first") from e
    keep = []
    for node in doc.items:
        if isinstance(node, sexpr.SList) and node.head == "rule" and not node.value(0, "").startswith(prefix):
            node.pre = ""
            keep.append(sexpr.Document([node], "").dumps())
    return keep


def apply(d: Data, s: Stackup, o: Options, project: Path, write: bool) -> list[str]:
    project = Path(project)
    if project.suffix in (".kicad_pcb", ".kicad_sch", ".kicad_dru"):
        project = project.with_suffix(".kicad_pro")
    pcb, dru = project.with_suffix(".kicad_pcb"), project.with_suffix(".kicad_dru")
    jobset = project.parent / jobset_file_name(d)
    if not pcb.exists():
        raise ApplyError(f"{pcb.name} not found next to {project.name}")
    rules = rules_for(d, s, o)
    changes = [f"target: {describe(d, s, o)}"]

    # -- board -------------------------------------------------------------------
    doc = sexpr.load(pcb)
    root = doc.root
    n = copper_layer_count(root)
    if n != s.layers:
        raise ApplyError(
            f"{pcb.name} has {n} copper layers but {s.id} has {s.layers}. Change the layer count first "
            "(Board Setup -> Board Stackup), or use Board Setup -> Import Settings with the stackup board "
            f"{board_path(d, s, o).relative_to(REPO_ROOT).as_posix()}.")
    setup = root.first("setup")
    if setup is None:
        setup = sexpr.build(["setup"])
        root.insert(next(i for i, it in enumerate(root.items) if it is root.first("layers")) + 1, setup, depth=0)
    new_stack = sexpr.parse("(x\n" + stackup_sexpr(d, s, o, indent="") + "\n)").root.first("stackup")
    old = setup.first("stackup")
    idx = next(i for i, it in enumerate(setup.items) if it is old) if old is not None else 1
    if old is not None:
        setup.remove(old)
    setup.insert(idx, new_stack, depth=1)
    changes.append(f"{pcb.name}: {'replaced' if old is not None else 'added'} the board stackup")
    th = board_thickness(d, s)
    general = root.first("general")
    if general is not None and general.first("thickness") is not None:
        general.first("thickness").set_value(0, th)
        changes.append(f"{pcb.name}: board thickness {th} mm")
    plot = setup.first("pcbplotparams")
    if plot is None:
        setup.append(sexpr.build(["pcbplotparams", ["subtractmaskfromsilk", "yes"]]), depth=1)
        changes.append(f"{pcb.name}: Gerbers subtract solder mask from silkscreen")
    elif plot.get("subtractmaskfromsilk") != "yes":
        node = plot.first("subtractmaskfromsilk")
        if node is None:
            plot.append(sexpr.build(["subtractmaskfromsilk", "yes"]), depth=2)
        else:
            node.set_value(0, "yes")
        changes.append(f"{pcb.name}: Gerbers subtract solder mask from silkscreen")

    # -- project -----------------------------------------------------------------
    if project.exists():
        pro = json.loads(project.read_text(encoding="utf-8"))
    else:
        pro = project_dict(d, s, o, project.stem, rules)
        changes.append(f"{project.name}: created")
    ds = pro.setdefault("board", {}).setdefault("design_settings", {})
    ds.setdefault("rules", {}).update(rules.board)
    changes.append(f"{project.name}: DRC limits ({', '.join(f'{a} {b}' for a, b in rules.summary[:2])}, ...)")
    widths = sorted({w for w in ds.get("track_widths", []) if w} | set(rules.track_widths))
    ds["track_widths"] = [0.0, *widths]
    vias = {(v["diameter"], v["drill"]) for v in ds.get("via_dimensions", []) if v.get("diameter")} | set(rules.vias)
    ds["via_dimensions"] = [{"diameter": 0.0, "drill": 0.0}] + [{"diameter": a, "drill": b} for a, b in sorted(vias)]
    ds.setdefault("rule_severities", {})["hole_to_hole"] = "error"
    ns = pro.setdefault("net_settings", {"meta": {"version": 5}})
    classes = ns.setdefault("classes", [])
    by_name = {c.get("name"): i for i, c in enumerate(classes)}
    imp_names = {p.name for p in rules.impedance}
    for c in netclasses_for(rules):
        name = c["name"]
        if name not in by_name:
            classes.append(c)
            changes.append(f"{project.name}: added netclass {name} (assign nets to it yourself)")
        elif name in imp_names and classes[by_name[name]] != c:
            classes[by_name[name]] = c
            changes.append(f"{project.name}: updated impedance netclass {name} for {s.id}")
    aliases = pro.setdefault("schematic", {}).setdefault("bus_aliases", {})
    added_aliases = [k for k in BUS_ALIASES if k not in aliases]
    for k in added_aliases:
        aliases[k] = list(BUS_ALIASES[k])
    if added_aliases:
        changes.append(f"{project.name}: added bus aliases {', '.join(added_aliases)}")
    tv = pro.setdefault("text_variables", {})
    for stale in ("JLC_STACKUP", "FAB_STACKUP"):      # older tools named the stackup; the board says it now
        tv.pop(stale, None)
    tv.update(text_variables(d))

    # -- custom rules ----------------------------------------------------------------
    kept = _user_dru_rules(dru, d.prefix)
    dru_new = dru_text(d, s, o, rules) + ("\n# Project rules\n" + "\n\n".join(kept) + "\n" if kept else "")
    changes.append(f"{dru.name}: {len(rules.dru)} {d.prefix} rules" + (f", kept {len(kept)} of your own" if kept else ""))
    changes.append(f"{jobset.name}: {'replaced' if jobset.exists() else 'added'} (one-click order files)")

    if write:
        backup = project.parent / f"{project.stem}-backups" / time.strftime("fabstack-%Y%m%d-%H%M%S")
        backup.mkdir(parents=True, exist_ok=True)
        for f in (project, pcb, dru, jobset):
            if f.exists():
                shutil.copy2(f, backup / f.name)
        changes.append(f"backup: {backup}")
        sexpr.save(doc, pcb)
        project.write_text(json.dumps(pro, indent=2) + "\n", encoding="utf-8", newline="\n")
        dru.write_text(dru_new, encoding="utf-8", newline="\n")
        jobset.write_text(jobset_text(d), encoding="utf-8", newline="\n")
    return changes
