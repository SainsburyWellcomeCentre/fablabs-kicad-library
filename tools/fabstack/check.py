"""Prove the generated rules work: build a board full of planted violations and run KiCad's DRC on it.

Each planted item either breaks a rule (and DRC must report it, at that item) or
sits just inside the limits (and DRC must stay quiet). What is expected is worked
out from the rules for the stackup and profile, so the same board tests them all.
Needs kicad-cli.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .data import Data, Options, Stackup, rules_for
from .generate import write_template

EPS = 1e-6
IGNORED = {"track_dangling", "lib_footprint_issues", "lib_footprint_mismatch", "via_dangling", "unconnected_items"}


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


@dataclass(frozen=True)
class Expect:
    type: str                       # KiCad violation type
    at: tuple[float, float]         # one of the items' positions
    severity: str = "error"


@dataclass
class Plant:
    items: list[str] = field(default_factory=list)
    expect: set[Expect] = field(default_factory=set)

    def add(self, item: str) -> None:
        self.items.append(item)

    def expect_if(self, cond: bool, typ: str, x: float, y: float, severity: str = "error") -> None:
        if cond:
            self.expect.add(Expect(typ, (round(x, 3), round(y, 3)), severity))


TH = '"*.Cu" "*.Mask"'
SMD = '"F.Cu" "F.Mask" "F.Paste"'


def _pad(num, kind: str, shape: str, x: float, y: float, size: str, layers: str, net: str, extra: str = "") -> str:
    net_s = f' (net "{net}")' if net else ""
    return (f'(pad "{num}" {kind} {shape} (at {x:g} {y:g}) (size {size}) {extra} (layers {layers}){net_s} '
            f'(uuid "{_u()}"))')


def _fp(name: str, x: float, y: float, *pads: str, extra: str = "") -> str:
    """A footprint at (x, y); pad positions are relative to it."""
    return f'(footprint "test:{name}" (layer "F.Cu") (uuid "{_u()}") (at {x:g} {y:g}) {extra} ' + " ".join(pads) + ")"


def _track(x0: float, y0: float, x1: float, y1: float, w: float, net: str, layer: str = "F.Cu") -> str:
    return (f'(segment (start {x0:g} {y0:g}) (end {x1:g} {y1:g}) (width {w:g}) (layer "{layer}") (net "{net}") '
            f'(uuid "{_u()}"))')


def planted(d: Data, s: Stackup, o: Options) -> Plant:
    """Board items and the violations DRC must report for them."""
    r = rules_for(d, s, o)
    b = r.board
    P = d.prefix
    rule = {x.name.removeprefix(f"{P}: "): x for x in r.dru}
    price = next((x for x in r.dru if x.constraint == "via_diameter"), None)
    pl = Plant()
    W = 0.2                                     # test tracks: wide enough for every stackup's minimum

    pl.add(f'(gr_rect (start 0 0) (end 100 60) (stroke (width 0.05) (type default)) (fill no) (layer "Edge.Cuts") '
           f'(uuid "{_u()}"))')

    # -- track width
    pl.add(_track(5, 5, 15, 5, 0.08, "W"))
    pl.expect_if(0.08 < b["min_track_width"] - EPS, "track_width", 5, 5)

    # -- vias (board limits and the price rule)
    for x, (dia, drill) in zip((20.0, 30.0, 40.0), ((0.3, 0.15), (0.4, 0.2), (0.45, 0.2))):
        pl.add(f'(via (at {x:g} 15) (size {dia}) (drill {drill}) (layers "F.Cu" "B.Cu") (uuid "{_u()}"))')
        pl.expect_if(drill < b["min_through_hole_diameter"] - EPS, "drill_out_of_range", x, 15)
        pl.expect_if(dia < b["min_via_diameter"] - EPS or bool(price and drill < 0.3 and dia < price.min - EPS),
                     "via_diameter", x, 15)

    # -- two through-hole pads, 0.6 mm on 0.4 mm holes, 0.7 mm apart, different nets
    pl.add(_fp("THT", 50, 10, _pad(1, "thru_hole", "circle", 0, 0, "0.6 0.6", TH, "A", "(drill 0.4)"),
               _pad(2, "thru_hole", "circle", 0.7, 0, "0.6 0.6", TH, "B", "(drill 0.4)")))
    for x in (50.0, 50.7):
        pl.expect_if(0.1 < rule["PTH annular ring"].min - EPS, "annular_width", x, 10)
    pl.expect_if(0.3 < rule["pad hole to pad hole"].min - EPS, "hole_to_hole", 50, 10)
    pl.expect_if(0.1 < rule["pad to pad"].min - EPS, "clearance", 50, 10)

    # -- an SMD pad 0.8 mm tall with 0.15 mm silk lines 0.125 mm (below) and 0.2 mm (above) from it
    pl.add(_fp("SILK", 10, 25, _pad(1, "smd", "rect", 0, 0, "1 0.8", SMD, "C"),
               extra=f'(fp_line (start -2 0.6) (end 2 0.6) (stroke (width 0.15) (type solid)) (layer "F.SilkS") '
                     f'(uuid "{_u()}")) (fp_line (start -2 -0.675) (end 2 -0.675) (stroke (width 0.15) (type solid)) '
                     f'(layer "F.SilkS") (uuid "{_u()}"))'))
    # KiCad reports silk over copper as a warning (the fab clips silk at mask openings anyway)
    pl.expect_if(0.125 < rule["silkscreen to pads"].min - EPS, "silk_over_copper", 10, 25, "warning")

    # -- plated slots: 0.3 mm (too narrow everywhere) and 0.6 mm (fine everywhere)
    pl.add(_fp("SLOT", 10, 40, _pad(1, "thru_hole", "oval", 0, 0, "1.4 1.8", TH, "S1", "(drill oval 0.3 0.8)"),
               _pad(2, "thru_hole", "oval", 5, 0, "1.4 2.4", TH, "S2", "(drill oval 0.6 1.4)")))
    pl.expect_if(0.3 < rule["plated slot width"].min - EPS, "drill_out_of_range", 10, 40)
    pl.expect_if(0.6 < rule["plated slot width"].min - EPS, "drill_out_of_range", 15, 40)

    # -- non-plated holes: 0.4 mm round, 0.8 mm and 1.2 mm wide slots
    pl.add(_fp("NPTH", 25, 40, _pad("", "np_thru_hole", "circle", 0, 0, "0.4 0.4", TH, "", "(drill 0.4)"),
               _pad("", "np_thru_hole", "oval", 5, 0, "0.8 2", TH, "", "(drill oval 0.8 2)"),
               _pad("", "np_thru_hole", "oval", 10, 0, "1.2 3", TH, "", "(drill oval 1.2 3)")))
    pl.expect_if(0.4 < rule["NPTH drill size"].min - EPS, "drill_out_of_range", 25, 40)
    pl.expect_if(0.8 < rule["NPTH slot width"].min - EPS, "drill_out_of_range", 30, 40)
    pl.expect_if(1.2 < rule["NPTH slot width"].min - EPS, "drill_out_of_range", 35, 40)

    # -- castellated pads: a 0.4 mm hole, and two 0.5 mm holes 0.48 mm apart (one net)
    cast = "(property pad_prop_castellated)"
    pl.add(_fp("CAST", 45, 40, _pad(1, "thru_hole", "circle", 0, 0, "1 1", TH, "K1", f"(drill 0.4) {cast}"),
               _pad(2, "thru_hole", "circle", 5, 0, "1 1", TH, "K2", f"(drill 0.5) {cast}"),
               _pad(3, "thru_hole", "circle", 5.98, 0, "1 1", TH, "K2", f"(drill 0.5) {cast}")))
    pl.expect_if(0.4 < rule["castellated hole size"].min - EPS, "drill_out_of_range", 45, 40)
    pl.expect_if(0.48 < rule["castellated hole to hole"].min - EPS, "hole_to_hole", 50, 40)

    # -- pad sizes: SMD 0.2 x 0.4 (warning) and 0.25 x 0.25; BGA 0.18 and 0.25
    bga = "(property pad_prop_bga)"
    smd_min = d.caps["pads"]["smd_min_size"]
    bga_min = d.caps["pads"]["bga_min_diameter"]
    pl.add(_fp("PADS", 10, 52, _pad(1, "smd", "rect", 0, 0, "0.2 0.4", SMD, "P1"),
               _pad(2, "smd", "rect", 3, 0, "0.25 0.25", SMD, "P2"),
               _pad(3, "smd", "circle", 6, 0, "0.18 0.18", SMD, "P3", bga),
               _pad(4, "smd", "circle", 9, 0, "0.25 0.25", SMD, "P4", bga)))
    sev = rule["SMD pad size"].severity or "error"
    pl.expect_if(0.2 < smd_min - EPS, "assertion_failure", 10, 52, sev)
    pl.expect_if(0.25 < smd_min - EPS, "assertion_failure", 13, 52, sev)
    pl.expect_if(0.18 < bga_min - EPS, "assertion_failure", 16, 52)
    pl.expect_if(0.25 < bga_min - EPS, "assertion_failure", 19, 52)

    # -- SMD pads 0.17 and 0.14 mm apart
    for x, gap in ((30.0, 0.17), (40.0, 0.14)):
        pl.add(_fp(f"PP{gap}", x, 52, _pad(1, "smd", "rect", 0, 0, "1 1", SMD, f"Q{x:g}a"),
                   _pad(2, "smd", "rect", 1 + gap, 0, "1 1", SMD, f"Q{x:g}b")))
        pl.expect_if(gap < rule["pad to pad"].min - EPS, "clearance", x, 52)

    # -- tracks 0.12 and 0.095 mm from a 1 x 1 mm pad, and 0.095 mm from a BGA pad
    pad_track = rule["pad to track"].min
    for y, gap in ((30.0, 0.12), (35.0, 0.095)):
        pl.add(_fp(f"PT{gap}", 55, y, _pad(1, "smd", "rect", 0, 0, "1 1", SMD, f"R{y:g}a")))
        pl.add(_track(54, y + 0.5 + gap + W / 2, 57, y + 0.5 + gap + W / 2, W, f"R{y:g}b"))
        pl.expect_if(gap < pad_track - EPS, "clearance", 55, y)
    pl.add(_fp("BGA", 75, 30, _pad(1, "smd", "circle", 0, 0, "0.3 0.3", SMD, "G1", bga)))
    pl.add(_track(74, 30.15 + 0.095 + W / 2, 77, 30.15 + 0.095 + W / 2, W, "G2"))
    bga_track = rule["BGA pad to track"].min if "BGA pad to track" in rule else pad_track
    pl.expect_if(0.095 < bga_track - EPS, "clearance", 75, 30)

    # -- multilayer: a track on In1.Cu 0.29 mm from a plated hole whose unused inner pads are removed
    if s.multilayer:
        pl.add(_fp("INNER", 85, 10, _pad(1, "thru_hole", "circle", 0, 0, "1 1", TH, "H1",
                                         "(drill 0.5) (remove_unused_layers yes) (keep_end_layers yes)")))
        y = 10 + 0.25 + 0.29 + W / 2
        pl.add(_track(83, y, 87, y, W, "H2", "In1.Cu"))
        inner = rule["PTH hole to inner-layer copper"].min
        pl.expect_if(0.29 < inner - EPS, "hole_clearance", 85, 10)
    return pl


def _positions(v: dict) -> list[tuple[float, float]]:
    return [(round(i["pos"]["x"], 3), round(i["pos"]["y"], 3)) for i in v.get("items", [])]


def check(d: Data, s: Stackup, o: Options, cli: str) -> list[str]:
    """Problems found (empty = the generated rules behave as intended)."""
    pl = planted(d, s, o)
    with tempfile.TemporaryDirectory() as tmp:
        folder = write_template(d, s, o, Path(tmp), name="check")
        pcb = folder / "check.kicad_pcb"
        pcb.write_text(pcb.read_text(encoding="utf-8").rstrip().rstrip(")") + "\n\t" + "\n\t".join(pl.items) + "\n)\n",
                       encoding="utf-8")
        report = folder / "drc.json"
        p = subprocess.run([cli, "pcb", "drc", "--format", "json", "--severity-all", "-o", str(report), str(pcb)],
                           capture_output=True, text=True)
        if not report.exists():
            return [f"kicad-cli drc failed: {(p.stdout + p.stderr).strip()[:300]}"]
        violations = [v for v in json.loads(report.read_text(encoding="utf-8")).get("violations", [])
                      if v["type"] not in IGNORED]
    seen: set[Expect] = set()
    problems = []
    for v in violations:
        pts = _positions(v)
        typ = "silk_over_copper" if v["type"].startswith("silk") else v["type"]
        hits = [e for e in pl.expect if e.type == typ and any(abs(e.at[0] - x) < 0.01 and abs(e.at[1] - y) < 0.01
                                                               for x, y in pts)]
        if not hits:
            problems.append(f"unexpected {v['severity']} {v['type']} at {pts}: {v.get('description', '')}")
            continue
        for e in hits:
            seen.add(e)
            if e.severity != v["severity"]:
                problems.append(f"{v['type']} at {e.at} is a {v['severity']}, expected {e.severity}")
    problems += [f"DRC missed {e.type} at {e.at}" for e in sorted(pl.expect - seen, key=str)]
    return problems
