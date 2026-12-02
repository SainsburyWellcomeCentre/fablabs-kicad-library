"""Prove the generated rules work: build a board full of planted violations and run KiCad's DRC on it.

Each planted item either breaks a rule (and DRC must report it at that spot) or
sits just inside the limits (and DRC must stay quiet). Needs kicad-cli.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from .data import Data, Options, Stackup, rules_for
from .generate import write_template


def find_kicad_cli() -> str | None:
    env = os.environ.get("KICAD_CLI")
    if env and Path(env).exists():
        return env
    found = shutil.which("kicad-cli")
    if found:
        return found
    cands = sorted(Path("C:/Program Files/KiCad").glob("*/bin/kicad-cli.exe"), reverse=True)
    mac = Path("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
    return str(cands[0]) if cands else (str(mac) if mac.exists() else None)


def _u() -> str:
    return str(uuid.uuid4())


def planted(d: Data, s: Stackup, o: Options) -> tuple[str, set[tuple[str, float, float]]]:
    """Board items and the (violation type, x, y) DRC must report for them."""
    r = rules_for(d, s, o)
    b = r.board
    dru = {x.name: x for x in r.dru}
    price = next((x for x in r.dru if x.constraint == "via_diameter"), None)

    def via_errors(dia: float, drill: float, x: float, y: float) -> set:
        out = set()
        if drill < b["min_through_hole_diameter"] - 1e-6:
            out.add(("drill_out_of_range", x, y))
        if dia < b["min_via_diameter"] - 1e-6 or (price and drill < 0.3 and dia < price.min - 1e-6):
            out.add(("via_diameter", x, y))
        return out

    items = [
        f'(gr_rect (start 0 0) (end 60 30) (stroke (width 0.05) (type default)) (fill no) (layer "Edge.Cuts") (uuid "{_u()}"))',
        f'(segment (start 5 5) (end 15 5) (width 0.08) (layer "F.Cu") (uuid "{_u()}"))',
    ]
    expect = {("track_width", 5.0, 5.0)} if 0.08 < b["min_track_width"] else set()
    for x, (dia, drill) in zip((20.0, 30.0, 40.0), ((0.3, 0.15), (0.4, 0.2), (0.45, 0.2))):
        items.append(f'(via (at {x} 15) (size {dia}) (drill {drill}) (layers "F.Cu" "B.Cu") (uuid "{_u()}"))')
        expect |= via_errors(dia, drill, x, 15.0)
    # two through-hole pads, 0.6 mm on 0.4 mm holes, 0.7 mm apart, on different nets
    items.append(
        f'(footprint "test:THT" (layer "F.Cu") (uuid "{_u()}") (at 50 10)'
        f' (pad "1" thru_hole circle (at 0 0) (size 0.6 0.6) (drill 0.4) (layers "*.Cu" "*.Mask") (net "A") (uuid "{_u()}"))'
        f' (pad "2" thru_hole circle (at 0.7 0) (size 0.6 0.6) (drill 0.4) (layers "*.Cu" "*.Mask") (net "B") (uuid "{_u()}")))')
    if 0.1 < dru["JLC: PTH annular ring"].min:
        expect |= {("annular_width", 50.0, 10.0), ("annular_width", 50.7, 10.0)}
    if 0.3 < dru["JLC: pad hole to pad hole"].min:
        expect.add(("hole_to_hole", 50.0, 10.0))
    if 0.1 < dru["JLC: pad to pad"].min:
        expect.add(("clearance", 50.0, 10.0))
    # an SMD pad 0.8 mm tall with 0.15 mm silk lines whose edges are 0.125 mm (below) and 0.2 mm (above) away
    items.append(
        f'(footprint "test:SILK" (layer "F.Cu") (uuid "{_u()}") (at 10 25)'
        f' (fp_line (start -2 0.6) (end 2 0.6) (stroke (width 0.15) (type solid)) (layer "F.SilkS") (uuid "{_u()}"))'
        f' (fp_line (start -2 -0.675) (end 2 -0.675) (stroke (width 0.15) (type solid)) (layer "F.SilkS") (uuid "{_u()}"))'
        f' (pad "1" smd rect (at 0 0) (size 1 0.8) (layers "F.Cu" "F.Mask" "F.Paste") (net "C") (uuid "{_u()}")))')
    silk = dru.get("JLC: silkscreen to pads")
    if silk and 0.125 < silk.min - 1e-6:
        expect.add(("silk_over_copper", "SILK"))
    return "\n\t" + "\n\t".join(items) + "\n", expect


IGNORED = {"track_dangling", "lib_footprint_issues", "lib_footprint_mismatch", "via_dangling", "unconnected_items"}


def check(d: Data, s: Stackup, o: Options, cli: str) -> list[str]:
    """Problems found (empty = the generated rules behave as intended)."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = write_template(d, s, o, Path(tmp), name="check")
        pcb = folder / "check.kicad_pcb"
        items, expect = planted(d, s, o)
        pcb.write_text(pcb.read_text(encoding="utf-8").rstrip().rstrip(")") + items + ")\n", encoding="utf-8")
        report = folder / "drc.json"
        p = subprocess.run([cli, "pcb", "drc", "--format", "json", "--severity-all", "-o", str(report), str(pcb)],
                           capture_output=True, text=True)
        if not report.exists():
            return [f"kicad-cli drc failed: {(p.stdout + p.stderr).strip()[:300]}"]
        got = set()
        for v in json.loads(report.read_text(encoding="utf-8")).get("violations", []):
            if v["type"] in IGNORED:
                continue
            # a two-item violation (hole to hole, clearance) may be reported at either item: use the lower-left one
            if v["type"].startswith("silk"):
                got.add((v["type"], "SILK"))       # silk findings are matched by type (one silk test item)
                continue
            pts = [(round(i["pos"]["x"], 1), round(i["pos"]["y"], 1)) for i in v.get("items", [])] or [(0.0, 0.0)]
            x, y = min(pts) if v["type"] in ("hole_to_hole", "clearance") else pts[0]
            got.add((v["type"], x, y))
    problems = [f"DRC missed {' at '.join(map(str, e))}" for e in sorted(expect - got, key=str)]
    problems += [f"unexpected {' at '.join(map(str, e))}" for e in sorted(got - expect, key=str)]
    return problems
