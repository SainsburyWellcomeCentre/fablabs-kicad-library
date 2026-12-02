"""Check every library footprint against JLCPCB's rules with KiCad's own DRC.

All footprints are placed side by side on a board that uses a JLC stackup and
its design rules (pads get unique nets so pad-to-pad clearance is checked);
then ``kicad-cli pcb drc`` runs and each violation is traced back to its
footprint. This catches silkscreen too close to pads, silk text too small or
thin, small annular rings, pads too close together and drills out of range.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .data import Data, Options, Stackup
from .generate import write_template

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fablib import sexpr  # noqa: E402

# Board-level noise that says nothing about a footprint on its own.
IGNORED = {"lib_footprint_issues", "lib_footprint_mismatch", "unconnected_items", "footprint_type_mismatch",
           "footprint_filters_mismatch", "track_dangling", "via_dangling", "isolated_copper",
           "starved_thermal", "footprint_symbol_mismatch", "extra_footprint", "missing_footprint"}


@dataclass
class Result:
    name: str
    violations: list[tuple[str, str, str]] = field(default_factory=list)   # (severity, type, description)


def _bbox(node: sexpr.SList) -> tuple[float, float, float, float]:
    xs, ys = [0.0], [0.0]
    for n in node.walk():
        if n.head in ("at", "start", "end", "center", "mid", "xy") and n is not node:
            try:
                xs.append(float(n.value(0)))
                ys.append(float(n.value(1)))
            except (TypeError, ValueError):
                pass
    return min(xs), min(ys), max(xs), max(ys)


def _place(path: Path, lib_name: str, ref: str, x: float, y: float) -> str:
    """A library footprint rewritten as a board footprint at (x, y) with reference `ref`."""
    root = sexpr.load(path).root
    name = root.value(0, path.stem)
    root.set_value(0, f"{lib_name}:{name}", string=True)
    for head in ("version", "generator", "generator_version"):
        n = root.first(head)
        if n is not None:
            root.remove(n)
    layer = root.first("layer")
    idx = next(i for i, it in enumerate(root.items) if it is layer) + 1 if layer is not None else 1
    root.insert(idx, sexpr.build(["at", x, y]), depth=1)
    root.insert(idx, sexpr.build(["uuid", sexpr.Q(str(uuid.uuid4()))]), depth=1)
    refs = [p for p in root.lists("property") if p.value(0) == "Reference"]
    for p in refs:
        p.set_value(1, ref, string=True)
    if not refs:   # DRC names items "... of <reference>": every footprint needs one to be traced back
        root.insert(idx, sexpr.build(["property", sexpr.Q("Reference"), sexpr.Q(ref), ["at", 0, 0, 0],
                                      ["layer", sexpr.Q("F.Fab")], ["hide", "yes"],
                                      ["uuid", sexpr.Q(str(uuid.uuid4()))],
                                      ["effects", ["font", ["size", 1, 1], ["thickness", 0.15]]]]), depth=1)
    for pad in root.lists("pad"):
        num = pad.value(0, "")
        kind = pad.value(1, "")
        if num and kind != "np_thru_hole" and pad.first("net") is None:
            pad.append(sexpr.build(["net", sexpr.Q(f"{ref}-{num}")]), depth=2)
    return sexpr.Document([root], "").dumps().strip()


def check_footprints(d: Data, s: Stackup, o: Options, cli: str, fp_paths: list[Path], lib_name: str,
                     gap: float = 6.0, row_width: float = 250.0) -> dict[str, Result]:
    results: dict[str, Result] = {}
    with tempfile.TemporaryDirectory() as tmp:
        folder = write_template(d, s, o, Path(tmp), name="footprints")
        pcb = folder / "footprints.kicad_pcb"
        items, refs = [], {}
        cx, cy, row_h = 0.0, 0.0, 0.0
        for i, path in enumerate(sorted(fp_paths, key=lambda p: p.name.lower())):
            x0, y0, x1, y1 = _bbox(sexpr.load(path).root)
            w, h = x1 - x0, y1 - y0
            if cx and cx + w > row_width:
                cx, cy, row_h = 0.0, cy + row_h + gap, 0.0
            ref = f"FP{i + 1}"
            refs[ref] = path.stem
            results[path.stem] = Result(path.stem)
            items.append(_place(path, lib_name, ref, round(gap + cx - x0, 4), round(gap + cy - y0, 4)))
            cx += w + gap
            row_h = max(row_h, h)
        right, bottom = row_width + 2 * gap + 50, cy + row_h + 2 * gap
        items.append(f'(gr_rect (start 0 0) (end {right:.3f} {bottom:.3f}) (stroke (width 0.05) (type default)) '
                     f'(fill no) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))')
        text = pcb.read_text(encoding="utf-8").rstrip().rstrip(")")
        pcb.write_text(text + "\n\t" + "\n\t".join(items) + "\n)\n", encoding="utf-8")

        report = folder / "drc.json"
        p = subprocess.run([cli, "pcb", "drc", "--format", "json", "--severity-all", "-o", str(report), str(pcb)],
                           capture_output=True, text=True)
        if not report.exists():
            raise RuntimeError(f"kicad-cli drc failed: {(p.stdout + p.stderr).strip()[:400]}")
        for v in json.loads(report.read_text(encoding="utf-8")).get("violations", []):
            if v["type"] in IGNORED:
                continue
            owners = {m.group(1) for it in v.get("items", []) for m in [re.search(r"\bof (FP\d+)\b", it.get("description", ""))] if m}
            for ref in owners or {"(board)"}:
                name = refs.get(ref, ref)
                results.setdefault(name, Result(name)).violations.append((v["severity"], v["type"], v["description"]))
    return results


def summarise(results: dict[str, Result]) -> dict[str, dict[str, int]]:
    """{violation type: {footprint: count}}"""
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in results.values():
        for _sev, typ, _desc in r.violations:
            out[typ][r.name] += 1
    return out
