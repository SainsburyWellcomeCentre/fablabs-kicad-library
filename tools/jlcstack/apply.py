"""Apply a JLCPCB stackup + design rules to an existing KiCad project.

Changes three files next to the .kicad_pro, after backing them up to
``<name>-backups/jlcstack-<time>/`` (KiCad's own, git-ignored backup folder):

* ``.kicad_pcb``  - the board stackup and board thickness (copper layer count must already match)
* ``.kicad_pro``  - the DRC limits, track/via presets (merged), missing netclasses, hole-to-hole severity
* ``.kicad_dru``  - JLC rules (``JLC...``) replaced; your own rules kept
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from .data import Data, Options, Stackup, rules_for
from .generate import NETCLASS_PATTERNS, NETCLASSES, board_thickness, describe, dru_text, netclass, project_dict, stackup_sexpr

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fablib import sexpr  # noqa: E402


class ApplyError(Exception):
    pass


def copper_layer_count(root: sexpr.SList) -> int:
    layers = root.first("layers")
    if layers is None:
        return 0
    return sum(1 for n in layers.lists() if len(n.items) > 1 and sexpr.unquote(n.items[1].text).endswith(".Cu"))


def _user_dru_rules(path: Path) -> list[str]:
    """Rules in an existing .kicad_dru that jlcstack did not write (names not starting with 'JLC')."""
    if not path.exists():
        return []
    text = "\n".join(ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#"))
    try:
        doc = sexpr.parse(text)
    except ValueError as e:
        raise ApplyError(f"{path.name} could not be read ({e}); fix it or move it away first") from e
    keep = []
    for node in doc.items:
        if isinstance(node, sexpr.SList) and node.head == "rule" and not node.value(0, "").startswith("JLC"):
            node.pre = ""
            keep.append(sexpr.Document([node], "").dumps())
    return keep


def apply(d: Data, s: Stackup, o: Options, project: Path, write: bool) -> list[str]:
    project = Path(project)
    if project.suffix in (".kicad_pcb", ".kicad_sch", ".kicad_dru"):
        project = project.with_suffix(".kicad_pro")
    pcb, dru = project.with_suffix(".kicad_pcb"), project.with_suffix(".kicad_dru")
    if not pcb.exists():
        raise ApplyError(f"{pcb.name} not found next to {project.name}")
    rules = rules_for(d, s, o)
    changes = [f"target: {describe(s, o)}"]

    # -- board -------------------------------------------------------------------
    doc = sexpr.load(pcb)
    root = doc.root
    n = copper_layer_count(root)
    if n != s.layers:
        raise ApplyError(
            f"{pcb.name} has {n} copper layers but {s.id} has {s.layers}. Change the layer count first "
            "(Board Setup -> Board Stackup), or use Board Setup -> Import Settings with the template board "
            f"templates/{s.id}/{s.id}.kicad_pcb.")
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
    th = board_thickness(d, s, o)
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
    have = {c.get("name") for c in ns.setdefault("classes", [])}
    for c in NETCLASSES:
        if c["name"] not in have:
            ns["classes"].append(netclass(c))
            changes.append(f"{project.name}: added netclass {c['name']}")
    if not ns.get("netclass_patterns"):
        ns["netclass_patterns"] = NETCLASS_PATTERNS
    pro.setdefault("text_variables", {})["JLC_STACKUP"] = s.id

    # -- custom rules ----------------------------------------------------------------
    kept = _user_dru_rules(dru)
    dru_new = dru_text(d, s, o, rules) + ("\n# Project rules\n" + "\n\n".join(kept) + "\n" if kept else "")
    changes.append(f"{dru.name}: {len(rules.dru)} JLC rules" + (f", kept {len(kept)} of your own" if kept else ""))

    if write:
        backup = project.parent / f"{project.stem}-backups" / time.strftime("jlcstack-%Y%m%d-%H%M%S")
        backup.mkdir(parents=True, exist_ok=True)
        for f in (project, pcb, dru):
            if f.exists():
                shutil.copy2(f, backup / f.name)
        changes.append(f"backup: {backup}")
        sexpr.save(doc, pcb)
        project.write_text(json.dumps(pro, indent=2) + "\n", encoding="utf-8", newline="\n")
        dru.write_text(dru_new, encoding="utf-8", newline="\n")
    return changes
