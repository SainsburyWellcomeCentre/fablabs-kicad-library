"""Turn a KiCad board into a fab order: BOM, placement (CPL), zipped Gerbers and pre-order checks.

This is the last step of the order jobset (jobset.py), run as

    python tools/fabstack order --fab jlcpcb --project <project folder>

with the DRC report (drc.json) and Gerber/drill files (gerbers/) already in the jobset's work
folder (JOBSET_OUTPUT_WORK_PATH). Without that variable it works in <project>/<fab>-order/.
It prints its report (KiCad's jobset records it as order-check.txt). When the board must not
be ordered as it is, it removes the Gerbers and writes no BOM or placement, and exits with
KiCad's "violations found" code (5): KiCad then marks the jobset as failed but still copies
the report and drc.json to the output folder, so the reason is there to read.

Needs KiCad 10.0.5 or later: earlier versions mangle the quoted paths in the jobset's command.
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
import math
import os
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from .data import FINISHES, Data, Stackup
from .jobset import file_name as jobset_file_name
from .jobset import output_folder

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fablib import sexpr  # noqa: E402

WORK_VAR = "JOBSET_OUTPUT_WORK_PATH"
VIOLATIONS_EXIT = 5                  # KiCad's CLI::EXIT_CODES::ERR_RC_VIOLATIONS: failed, but outputs are kept
KICAD_FINISH = {v: k for k, v in FINISHES.items()}       # KiCad copper_finish -> our name
EDGE_SHAPES = ("gr_line", "gr_rect", "gr_arc", "gr_circle", "gr_poly", "gr_curve")
FP_EDGE_SHAPES = ("fp_line", "fp_rect", "fp_arc", "fp_circle", "fp_poly", "fp_curve")


class OrderError(Exception):
    pass


# --------------------------------------------------------------------------- reading the board

@dataclass
class Part:
    ref: str
    value: str
    footprint: str                   # name without library
    library: str                     # library nickname ("" if none)
    bottom: bool
    x: float
    y: float
    rotation: float
    fields: dict[str, str]
    attrs: set[str]
    tht: bool = False
    castellated: bool = False
    min_bga_pad: float | None = None

    @property
    def in_bom(self) -> bool:
        return not ({"dnp", "exclude_from_bom", "board_only"} & self.attrs) and bool(self.ref) \
            and not self.ref.startswith("#") and "*" not in self.ref

    @property
    def in_cpl(self) -> bool:
        return self.in_bom and "exclude_from_pos_files" not in self.attrs


@dataclass
class Board:
    path: Path
    layers: int
    thickness: float
    finish: str                      # our name ("ENIG"), or "" when not set
    parts: list[Part]
    outline: tuple[float, float, float, float] | None     # x0, y0, x1, y1
    min_via_drill: float | None
    min_pad_drill: float | None
    # copper thicknesses and each dielectric's ply thicknesses, top to bottom (empty: no stackup in the board)
    stack: tuple[tuple[float, ...], tuple[tuple[float, ...], ...]] = ((), ())

    @property
    def size(self) -> tuple[float, float]:
        if not self.outline:
            return 0.0, 0.0
        x0, y0, x1, y1 = self.outline
        return round(x1 - x0, 2), round(y1 - y0, 2)


def _f(node: sexpr.SList | None, i: int = 0, default: float = 0.0) -> float:
    if node is None:
        return default
    v = node.value(i)
    return float(v) if v not in (None, "") else default


def _shape_points(node: sexpr.SList) -> list[tuple[float, float]]:
    pts = []
    for key in ("start", "end", "mid", "center"):
        n = node.first(key)
        if n is not None:
            pts.append((_f(n, 0), _f(n, 1)))
    if node.head in ("gr_circle", "fp_circle") and node.first("center") is not None and node.first("end") is not None:
        (cx, cy), (ex, ey) = (_f(node.first("center"), 0), _f(node.first("center"), 1)), \
                             (_f(node.first("end"), 0), _f(node.first("end"), 1))
        r = math.hypot(ex - cx, ey - cy)
        pts += [(cx - r, cy - r), (cx + r, cy + r)]
    if node.head in ("gr_arc", "fp_arc") and len(pts) >= 3:
        pts += _arc_extremes(*pts[:3])
    pts_node = node.first("pts")
    if pts_node is not None:
        pts += [(_f(xy, 0), _f(xy, 1)) for xy in pts_node.lists("xy")]
    return pts


def _arc_extremes(a, b, c) -> list[tuple[float, float]]:
    """Points where an arc through start a, end b and mid c reaches its circle's extremes."""
    (x1, y1), (x2, y2), (x3, y3) = a, c, b
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return []
    ux = ((x1**2 + y1**2) * (y2 - y3) + (x2**2 + y2**2) * (y3 - y1) + (x3**2 + y3**2) * (y1 - y2)) / d
    uy = ((x1**2 + y1**2) * (x3 - x2) + (x2**2 + y2**2) * (x1 - x3) + (x3**2 + y3**2) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)

    def ang(p):
        return math.atan2(p[1] - uy, p[0] - ux)

    s, m, e = ang(a), ang(c), ang(b)
    span_ccw = (e - s) % (2 * math.pi)
    ccw = (m - s) % (2 * math.pi) < span_ccw
    out = []
    for k in range(4):
        t = k * math.pi / 2
        off = ((t - s) if ccw else (s - t)) % (2 * math.pi)
        if off <= (span_ccw if ccw else (2 * math.pi - span_ccw)):
            out.append((ux + r * math.cos(t), uy + r * math.sin(t)))
    return out


def _to_board(fx: float, fy: float, rot: float, pts):
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    return [(fx + x * c + y * s, fy - x * s + y * c) for x, y in pts]


def _stack(stack: sexpr.SList | None) -> tuple[tuple[float, ...], tuple[tuple[float, ...], ...]]:
    """The board's physical stackup as thicknesses: what tells one of the fab's stackups from another."""
    copper, dielectrics = [], []
    for layer in (stack.lists("layer") if stack is not None else []):
        plies = tuple(round(_f(n), 4) for n in layer.lists("thickness"))
        if layer.get("type") == "copper":
            copper.append(plies[0] if plies else 0.0)
        elif layer.value(0, "").startswith("dielectric"):
            dielectrics.append(plies)
    return tuple(copper), tuple(dielectrics)


def stackup_key(s: Stackup) -> tuple[tuple[float, ...], tuple[tuple[float, ...], ...]]:
    return (tuple(round(c, 4) for c in s.copper),
            tuple(tuple(round(t, 4) for _, t in x.plies) for x in s.dielectrics))


def identify_stackup(d: Data, b: Board) -> list[Stackup]:
    """The fab's stackups whose layers are the board's (two of JLC's have identical layers), default first."""
    found = [s for s in d.stackups.values() if s.layers == b.layers and stackup_key(s) == b.stack]
    return sorted(found, key=lambda s: (not s.default, s.id))


def read_board(pcb: Path) -> Board:
    root = sexpr.load(pcb).root
    layers = sum(1 for n in (root.first("layers") or sexpr.SList()).lists()
                 if len(n.items) > 1 and sexpr.unquote(n.items[1].text).endswith(".Cu"))
    thickness = _f((root.first("general") or sexpr.SList()).first("thickness"))
    setup = root.first("setup")
    stack = setup.first("stackup") if setup is not None else None
    finish_raw = stack.get("copper_finish", 0, "") if stack is not None else ""
    finish = KICAD_FINISH.get(finish_raw, "" if finish_raw in ("", "None") else finish_raw)

    edge: list[tuple[float, float]] = []
    for node in root.lists():
        if node.head in EDGE_SHAPES and node.get("layer") == "Edge.Cuts":
            edge += _shape_points(node)

    parts = []
    pad_drills = []
    for fp in root.lists("footprint"):
        lib_id = fp.value(0) or ""
        library, name = lib_id.split(":", 1) if ":" in lib_id else ("", lib_id)
        at = fp.first("at")
        x, y, rot = _f(at, 0), _f(at, 1), _f(at, 2)
        props = {p.value(0): (p.value(1) or "") for p in fp.lists("property")}
        attr = fp.first("attr")
        attrs = set(attr.values()) if attr is not None else set()
        part = Part(props.get("Reference", ""), props.get("Value", ""), name, library, fp.get("layer") == "B.Cu",
                    x, y, rot, props, attrs, tht="through_hole" in attrs)
        for pad in fp.lists("pad"):
            pad_props = {p.value(0) for p in pad.lists("property")}
            if "pad_prop_castellated" in pad_props:
                part.castellated = True
            if "pad_prop_bga" in pad_props:
                size = min(_f(pad.first("size"), 0), _f(pad.first("size"), 1))
                part.min_bga_pad = size if part.min_bga_pad is None else min(part.min_bga_pad, size)
            drill = pad.first("drill")
            if drill is not None and pad.value(1) == "thru_hole":
                nums = [float(v) for v in drill.values() if re.fullmatch(r"-?\d+(\.\d+)?", v or "")]
                if nums:
                    pad_drills.append(min(nums))
        for node in fp.lists():
            if node.head in FP_EDGE_SHAPES and node.get("layer") == "Edge.Cuts":
                edge += _to_board(x, y, rot, _shape_points(node))
        parts.append(part)
    vias = [_f(v.first("drill")) for v in root.lists("via") if v.first("drill") is not None]
    outline = None
    if edge:
        xs, ys = [p[0] for p in edge], [p[1] for p in edge]
        outline = (min(xs), min(ys), max(xs), max(ys))
    return Board(pcb, layers, thickness, finish, parts, outline, min(vias) if vias else None,
                 min(pad_drills) if pad_drills else None, _stack(stack))


# --------------------------------------------------------------------------- BOM and placement

def _natural(ref: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", ref)]


def bom_rows(d: Data, parts: list[Part]) -> list[dict[str, str]]:
    field_name = d.cfg["parts"]["number_field"]
    groups: dict[tuple[str, str, str], list[str]] = {}
    for p in parts:
        if p.in_bom:
            groups.setdefault((p.value, p.footprint, p.fields.get(field_name, "").strip()), []).append(p.ref)
    rows = []
    for (value, fp, number), refs in groups.items():
        refs.sort(key=_natural)
        rows.append({"Comment": value, "Designator": ",".join(refs), "Footprint": fp, field_name: number})
    rows.sort(key=lambda r: _natural(r["Designator"].split(",")[0]))
    return rows


@dataclass
class Correction:
    degrees: float
    source: str                      # "field" | glob from rotations.toml
    verified: bool


def correction(d: Data, p: Part) -> Correction | None:
    fld = d.cfg.get("cpl", {}).get("rotation_field")
    if fld and p.fields.get(fld, "").strip():
        try:
            return Correction(float(p.fields[fld]), "field", True)
        except ValueError:
            return None
    libraries = d.rotations.get("libraries")
    if libraries and not any(fnmatchcase(p.library, g) for g in libraries):
        return None                  # e.g. footprints converted from the fab's own library: already its way round
    for glob, c in d.rotations.get("corrections", {}).items():
        if fnmatchcase(p.footprint, glob):
            return Correction(float(c["degrees"]), glob, bool(c.get("verified", False)))
    return None


def _num(x: float) -> str:
    s = f"{x:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def cpl_rotation(d: Data, p: Part) -> tuple[float, Correction | None]:
    rot = p.rotation % 360
    if p.bottom and d.cfg["cpl"].get("bottom_rotation") == "180-minus":
        rot = (180 - rot) % 360
    c = correction(d, p)
    if c:
        rot = (rot - c.degrees) % 360 if p.bottom else (rot + c.degrees) % 360
    return round(rot, 4) % 360, c


def cpl_rows(d: Data, parts: list[Part]) -> tuple[list[dict[str, str]], list[tuple[Part, Correction]]]:
    cpl = d.cfg["cpl"]
    rows, corrected = [], []
    for p in sorted((p for p in parts if p.in_cpl), key=lambda p: _natural(p.ref)):
        rot, c = cpl_rotation(d, p)
        if c:
            corrected.append((p, c))
        rows.append({"Designator": p.ref, "Mid X": _num(p.x), "Mid Y": _num(-p.y),
                     "Layer": cpl["bottom"] if p.bottom else cpl["top"], "Rotation": _num(rot)})
    return rows, corrected


def write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\r\n")
        w.writeheader()
        w.writerows(rows)


# --------------------------------------------------------------------------- report

@dataclass
class Report:
    title: str
    form: list[tuple[str, str]] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    check: list[str] = field(default_factory=list)

    def text(self) -> str:
        out = [self.title, ""]
        if self.errors:
            out += ["ERRORS - fix these before ordering (no order files were made):"]
            out += [f"  - {e}" for e in self.errors] + [""]
        if self.form:
            out += ["Order form:"] + [f"  {a:24} {b}" for a, b in self.form] + [""]
        if self.files:
            out += ["Files:"] + [f"  {f}" for f in self.files] + [""]
        if self.warnings:
            out += ["Warnings:"] + [f"  - {w}" for w in self.warnings] + [""]
        if self.check:
            out += ["Check in the fab's placement preview:"] + [f"  - {c}" for c in self.check] + [""]
        if not self.errors:
            out.append("Ready to order." if not self.warnings else "Ready to order once the warnings are understood.")
        return "\n".join(out).rstrip() + "\n"


def _refs(parts: list[Part], limit: int = 12) -> str:
    refs = sorted((p.ref for p in parts), key=_natural)
    return ", ".join(refs[:limit]) + (f" and {len(refs) - limit} more" if len(refs) > limit else "")


def _max_size(caps: dict, layers: int, thickness: float) -> list[float]:
    board = caps["board"]
    if thickness < 0.8 and "max_size_thin" in board:
        return board["max_size_thin"]
    key = "1" if layers <= 1 else "2" if layers == 2 else "4" if layers <= 4 else "6+"
    return board["max_size"][key]


def check_board(d: Data, b: Board, s: Stackup | None, report: Report, same: list[Stackup] = ()) -> None:
    caps = d.caps
    board = caps["board"]
    nominal = s.thickness if s else min(board["thicknesses"] + board.get("thicknesses_12_layers_up", []),
                                        key=lambda t: abs(t - b.thickness))
    w, h = b.size
    if not b.outline:
        report.errors.append("the board has no outline on Edge.Cuts")
    else:
        lo = board["min_size"]
        hi = _max_size(caps, b.layers, nominal)
        if min(w, h) < min(lo) or max(w, h) < max(lo):
            report.errors.append(f"the board is {w} x {h} mm; {d.name}'s smallest is {lo[0]} x {lo[1]} mm")
        if not (max(w, h) <= max(hi) and min(w, h) <= min(hi)):
            report.errors.append(f"the board is {w} x {h} mm; {d.name}'s largest for {b.layers} layers is "
                                 f"{hi[0]} x {hi[1]} mm")
    if abs(nominal - b.thickness) > 0.1 and not s:
        report.warnings.append(f"board thickness {b.thickness} mm is not one of {d.name}'s "
                               f"({', '.join(f'{t:g}' for t in board['thicknesses'])} mm)")
    if b.finish:
        if b.finish not in board["finishes"]:
            report.errors.append(f"{d.name} doesn't offer the finish {b.finish!r}")
        if "HASL" in b.finish and b.layers > board["hasl_max_layers"]:
            report.errors.append(f"HASL is not available on {b.layers}-layer boards: choose ENIG "
                                 "(Board Setup -> Board Stackup -> copper finish)")
        if "HASL" in b.finish and nominal < board["hasl_min_thickness"]:
            report.errors.append(f"HASL is not available on boards under {board['hasl_min_thickness']} mm: choose ENIG")
    via = caps["via"]
    holes = [x for x in (b.min_via_drill, b.min_pad_drill) if x is not None]
    hole = min(holes) if holes else None
    if hole is not None and hole < via["thin_board_min_drill"] - 1e-6:
        report.errors.append(f"{_num(hole)} mm holes are smaller than {d.name} can drill")
    elif hole is not None and hole < via["min_drill"] - 1e-6:
        thin_ok = nominal <= via["thin_board_max_thickness"] and b.finish in via["thin_board_finishes"]
        msg = (f"{_num(hole)} mm holes are only made on boards up to {via['thin_board_max_thickness']} mm thick "
               f"with {' or '.join(via['thin_board_finishes'])}")
        (report.warnings if thin_ok else report.errors).append(msg + (" (they cost extra)" if thin_ok else ""))
    cast = [p for p in b.parts if p.castellated]
    if cast:
        cc = caps["castellated"]
        if min(w, h) < min(cc["min_board"]) or max(w, h) < max(cc["min_board"]):
            report.errors.append(f"castellated holes need a board of at least {cc['min_board'][0]} x "
                                 f"{cc['min_board'][1]} mm")
        if nominal < cc["min_thickness"]:
            report.errors.append(f"castellated holes need a board at least {cc['min_thickness']} mm thick")
    small_bga = [p for p in b.parts if p.min_bga_pad is not None and p.min_bga_pad < caps["pads"]["bga_enig_below"]]
    if small_bga and b.finish != "ENIG":
        report.warnings.append(f"BGA pads under {caps['pads']['bga_enig_below']} mm need ENIG ({_refs(small_bga)})")

    # order form
    form = report.form
    form.append(("Layers", str(b.layers)))
    if b.outline:
        form.append(("Dimensions", f"{w} x {h} mm"))
    form.append(("PCB thickness", f"{nominal:g} mm"))
    form.append(("Surface finish", b.finish or "(not set in the board: choose one)"))
    if s:
        form.append(("Copper weight", f"{s.outer_oz:g} oz outer" + (f", {s.inner_oz:g} oz inner" if s.multilayer else "")))
        if s.multilayer:
            others = "".join(f" (or {x.id}: the same layers)" for x in same)
            form.append(("Layer stackup", "No requirement" if s.id.endswith("-NOREQ") else
                         s.id + (" (also the default)" if s.default else "") + others))
    form.append(("Castellated holes", f"Yes ({_refs(cast)})" if cast else "No"))
    if holes:
        form.append(("Min via hole / PTH", f"{_num(b.min_via_drill) if b.min_via_drill is not None else '-'} / "
                                           f"{_num(b.min_pad_drill) if b.min_pad_drill is not None else '-'} mm"))


def check_parts(d: Data, b: Board, report: Report) -> None:
    pcfg = d.cfg["parts"]
    num_field, type_field = pcfg["number_field"], pcfg.get("type_field", "")
    bom = [p for p in b.parts if p.in_bom]
    if not bom:
        return
    missing = [p for p in bom if not p.fields.get(num_field, "").strip()]
    if missing:
        report.warnings.append(f"no {num_field!r} (won't be assembled): {_refs(missing)}")
    odd = [p for p in bom if p.fields.get(num_field, "").strip()
           and not re.fullmatch(r"C\d+", p.fields[num_field].strip())]
    if odd:
        report.warnings.append(f"{num_field!r} doesn't look like a part number (C12345): {_refs(odd)}")
    by_number: dict[str, set[tuple[str, str]]] = {}
    for p in bom:
        n = p.fields.get(num_field, "").strip()
        if n:
            by_number.setdefault(n, set()).add((p.value, p.footprint))
    for n, uses in sorted(by_number.items()):
        if len(uses) > 1:
            report.warnings.append(f"{n} is used for different parts: " +
                                   "; ".join(f"{v} ({fp})" for v, fp in sorted(uses)))
    fee = {p.fields.get(num_field, "").strip() for p in bom
           if type_field and p.fields.get(type_field, "").strip() in pcfg.get("fee_types", [])}
    fee.discard("")
    tht = [p for p in bom if p.tht]
    lines = len({(p.value, p.footprint, p.fields.get(num_field, "")) for p in bom})
    extra = f"; {len(fee)} {'/'.join(pcfg.get('fee_types', []))} part{'s' if len(fee) != 1 else ''} (each adds a loading fee)" \
        if fee else ""
    report.form.append(("Assembly", f"{lines} BOM lines, {len(bom)} parts{extra}"))
    if tht:
        report.form.append(("Through-hole parts", f"{len(tht)} ({_refs(tht, 8)}) - soldered separately"))
    sides = {p.bottom for p in bom if p.in_cpl}
    if len(sides) == 2:
        report.form.append(("Assembly sides", "both (costs more than one side)"))


def check_drc(drc: Path, report: Report) -> None:
    data = json.loads(drc.read_text(encoding="utf-8"))
    live = [v for v in data.get("violations", []) if not v.get("excluded")]
    errors = [v for v in live if v.get("severity") == "error"]
    warnings = [v for v in live if v.get("severity") == "warning"]
    unrouted = [v for v in data.get("unconnected_items", []) if not v.get("excluded")]
    parity = [v for v in data.get("schematic_parity", []) if not v.get("excluded")]
    if errors:
        kinds: dict[str, int] = {}
        for v in errors:
            kinds[v.get("type", "?")] = kinds.get(v.get("type", "?"), 0) + 1
        report.errors.append(f"DRC: {len(errors)} errors (" + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items()))
                             + "). Fix them, or exclude the ones that are fine in the DRC dialog")
    if unrouted:
        report.errors.append(f"DRC: {len(unrouted)} unrouted connections")
    if warnings:
        report.warnings.append(f"DRC: {len(warnings)} warnings (see drc.json or the DRC dialog)")
    if parity:
        report.warnings.append(f"the board differs from the schematic in {len(parity)} places (Update PCB from Schematic)")


# --------------------------------------------------------------------------- the order

def find_project(path: Path | None) -> Path:
    """The .kicad_pro for a folder or file; with none given, KiCad's project (KIPRJMOD) or this folder."""
    if path is None or "${" in str(path):
        path = Path(os.environ.get("KIPRJMOD") or Path.cwd())
    path = Path(path)
    if path.suffix in (".kicad_pro", ".kicad_pcb"):
        return path.with_suffix(".kicad_pro")
    pros = sorted(path.glob("*.kicad_pro"))
    if len(pros) != 1:
        raise OrderError(f"expected one .kicad_pro in {path}, found {len(pros)}")
    return pros[0]


def make_order(d: Data, project: Path | None, out: Path | None = None, skip_drc: bool = False) -> Report:
    pro = find_project(project)
    pcb = pro.with_suffix(".kicad_pcb")
    if not pcb.exists():
        raise OrderError(f"{pcb.name} not found")
    work = out or (Path(os.environ[WORK_VAR]) if os.environ.get(WORK_VAR) else pro.parent / output_folder(d))
    work.mkdir(parents=True, exist_ok=True)
    stem = pro.stem
    report = Report(f"{d.name} order check for {stem} ({_dt.date.today().isoformat()})")

    variables = {}
    if pro.exists():
        variables = json.loads(pro.read_text(encoding="utf-8")).get("text_variables", {}) or {}
    b = read_board(pcb)
    s, same = None, []
    if variables.get("FAB") and variables["FAB"] != d.name:
        report.warnings.append(f"the project is set up for {variables['FAB']}, not {d.name}")
    else:
        found = identify_stackup(d, b)
        if found:
            s, same = found[0], found[1:]
        elif b.layers > 2:
            report.warnings.append(f"the board's stackup is not one of {d.name}'s: take one with Board Setup -> "
                                   f"Import Settings from fabs/{d.fab}/stackups/ (or pick it on the order form)")

    if not skip_drc:
        drc = work / "drc.json"
        if not drc.exists():
            report.errors.append(f"no DRC report ({drc}); run the order jobset, or pass --skip-drc")
        else:
            check_drc(drc, report)
    check_board(d, b, s, report, same)
    check_parts(d, b, report)

    gerbers = work / "gerbers"
    gerber_files = sorted(f for f in gerbers.iterdir() if f.is_file()) if gerbers.is_dir() else []
    if not skip_drc:
        if not gerber_files:
            report.errors.append(f"no Gerber files in {gerbers}; run the order jobset")
        elif not any(f.suffix.lower() in (".drl", ".xln") for f in gerber_files):
            report.errors.append("no drill files among the Gerbers")
        else:
            copper = sum(1 for f in gerber_files if f.stem.endswith("_Cu"))
            if copper < b.layers:
                report.errors.append(f"Gerbers for {copper} copper layers, but the board has {b.layers}: replace "
                                     f"{jobset_file_name(d)} with the one in the library's templates/ folder")
    zip_path = work / f"{stem}-gerbers.zip"
    bom_path, cpl_path = work / f"{stem}-bom.csv", work / f"{stem}-cpl.csv"
    if report.errors:                       # nothing that could be uploaded by mistake
        if gerbers.is_dir():
            shutil.rmtree(gerbers)
        for stale in (zip_path, bom_path, cpl_path):
            stale.unlink(missing_ok=True)
        return _finish(work, report)

    # BOM + CPL
    bom = bom_rows(d, b.parts)
    cpl, corrected = cpl_rows(d, b.parts)
    if bom:
        write_csv(bom_path, d.cfg["bom"]["columns"], bom)
        write_csv(cpl_path, d.cfg["cpl"]["columns"], cpl)
        report.files += [f"{stem}-bom.csv ({len(bom)} lines)", f"{stem}-cpl.csv ({len(cpl)} placements)"]
    unverified = [(p, c) for p, c in corrected if not c.verified]
    if unverified:
        report.check.append("rotation corrections not yet confirmed on an order: " + ", ".join(
            f"{p.ref} {c.degrees:+g} ({p.footprint})" for p, c in sorted(unverified, key=lambda pc: _natural(pc[0].ref))[:20])
            + (f" and {len(unverified) - 20} more" if len(unverified) > 20 else ""))
    if cpl:
        report.check.append("every part's orientation and pin 1 (then record confirmed corrections in "
                            f"fabs/{d.fab}/rotations.toml)")

    # Gerbers + drill -> one zip
    if gerber_files:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for f in gerber_files:
                z.write(f, f.name)
        shutil.rmtree(gerbers)
        report.files.insert(0, f"{zip_path.name} ({len(gerber_files)} files: upload this)")
    return _finish(work, report)


def _finish(work: Path, report: Report) -> Report:
    if WORK_VAR not in os.environ:          # run by hand: KiCad isn't recording the output for us
        (work / "order-check.txt").write_text(report.text(), encoding="utf-8", newline="\n")
    return report
