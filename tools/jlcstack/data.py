"""JLCPCB capabilities and stackups (jlcpcb/*.toml) and the KiCad rules derived from them."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = REPO_ROOT / "jlcpcb"

PROFILES = ("standard", "minimum")
# KiCad turns arcs and circles into polygons within the board's max_error (0.005 mm in our projects), so a
# round pad whose ring is exactly at a limit measures up to this much under it.
ARC_ALLOWANCE = 0.005
FINISHES = {  # our name -> KiCad copper_finish
    "HASL": "HAL SnPb", "LeadFree-HASL": "HAL lead-free", "ENIG": "ENIG", "OSP": "OSP",
}


@dataclass
class Dielectric:
    type: str                                  # "core" | "prepreg"
    plies: list[tuple[str, float]]

    @property
    def thickness(self) -> float:
        return sum(t for _, t in self.plies)


@dataclass
class Stackup:
    id: str
    layers: int
    thickness: float
    dielectrics: list[Dielectric]
    derived: bool = False
    note: str = ""

    def copper(self, outer: float, inner: float) -> list[float]:
        return [outer] + [inner] * (self.layers - 2) + [outer]

    def total(self, outer: float, inner: float, mask: float = 0.0) -> float:
        return sum(self.copper(outer, inner)) + sum(d.thickness for d in self.dielectrics) + 2 * mask


@dataclass
class Options:
    profile: str = "standard"
    outer_oz: float = 1
    inner_oz: float = 0.5
    finish: str = "ENIG"
    company: str = "Sainsbury Wellcome Centre"


@dataclass
class Data:
    caps: dict
    stack_cfg: dict
    stackups: dict[str, Stackup] = field(default_factory=dict)

    def copper_mm(self, oz: float, inner: bool) -> float:
        c = self.stack_cfg["copper"]
        if inner and oz == 0.5:
            return c["inner_mm"]
        if not inner and oz == 1:
            return c["outer_mm"]
        return round(oz * c["oz_to_mm"], 4)

    def material(self, name: str) -> dict:
        return self.stack_cfg["materials"][name]


def load(data_dir: Path = DATA_DIR) -> Data:
    with open(data_dir / "capabilities.toml", "rb") as f:
        caps = tomllib.load(f)
    with open(data_dir / "stackups.toml", "rb") as f:
        st = tomllib.load(f)
    d = Data(caps, st)
    for s in st["stackup"]:
        d.stackups[s["id"]] = Stackup(
            s["id"], s["layers"], s["thickness"],
            [Dielectric(x["type"], [(m, float(t)) for m, t in x["plies"]]) for x in s["dielectrics"]],
            s.get("derived", False), s.get("note", ""))
    return d


# --------------------------------------------------------------------------- rules

@dataclass
class DruRule:
    name: str
    constraint: str
    min: float | None = None
    max: float | None = None
    condition: str = ""
    layer: str = ""
    why: str = ""


@dataclass
class Rules:
    board: dict                     # .kicad_pro board.design_settings.rules
    dru: list[DruRule]
    track_widths: list[float]
    vias: list[tuple[float, float]] # (diameter, drill)
    summary: list[tuple[str, str]]  # human-readable (rule, value) pairs


def rules_for(d: Data, s: Stackup, o: Options) -> Rules:
    if o.profile not in PROFILES:
        raise ValueError(f"profile must be one of {PROFILES}")
    c = d.caps
    ml = s.layers > 2
    if o.outer_oz not in (1, 2):
        raise ValueError("rules are only defined for 1 oz and 2 oz outer copper")
    std = o.profile == "standard"
    tw = c["trace"][f"width_{'multilayer' if ml else '2layer'}_{'2oz' if o.outer_oz == 2 else '1oz'}"]
    via, pth, cl, silk, mask = c["via"], c["pth"], c["clearance"], c["silkscreen"], c["soldermask"]

    min_drill = via["standard_price_min_drill"] if std else via["min_drill"]
    min_via = round(via["standard_price_small_hole_limit"] + 2 * via["min_annular"], 4) if std else via["min_diameter"]
    if o.outer_oz == 2:
        annular = pth["annular_2oz"]
    elif ml:
        annular = pth["annular_multilayer_1oz_recommended" if std else "annular_multilayer_1oz_min"]
    else:
        annular = pth["annular_2layer_1oz_recommended" if std else "annular_2layer_1oz_min"]
    pth_to_track = cl["pth_hole_to_track_recommended" if std else "pth_hole_to_track_min"]

    board = {
        "min_clearance": tw,
        "min_track_width": tw,
        "min_copper_edge_clearance": cl["copper_to_routed_edge"],
        "min_hole_clearance": cl["via_hole_to_track"],
        "min_hole_to_hole": cl["via_hole_to_via_hole"],
        "min_through_hole_diameter": min_drill,
        "min_via_diameter": min_via,
        "min_via_annular_width": via["min_annular"],
        "min_text_height": silk["min_text_height"],
        "min_text_thickness": silk["min_line_width"],
        # KiCad's board-level silk clearance only checks silk against other silk, which JLC doesn't
        # care about, so it stays at KiCad's default. Silk to pads is the custom rule below.
        "min_silk_clearance": 0.0,
        "solder_mask_clearance": mask["expansion"],
        "solder_mask_to_copper_clearance": cl["mask_opening_to_track"],
    }

    pad_pad = "A.Type == 'Pad' && B.Type == 'Pad'"
    pth_pad = "A.Type == 'Pad' && A.Pad_Type == 'Through-hole'"
    dru = [
        DruRule("JLC: pad hole to pad hole", "hole_to_hole", cl["pad_hole_to_pad_hole"], condition=pad_pad),
        DruRule("JLC: pad to pad", "clearance", cl["smd_pad_to_pad"], condition=pad_pad,
                why="different-net pads"),
        DruRule("JLC: PTH hole to copper", "hole_clearance", pth_to_track, condition=pth_pad),
        DruRule("JLC: PTH annular ring", "annular_width", round(annular - ARC_ALLOWANCE, 4), condition=pth_pad,
                why=f"JLC: {annular} mm, less {ARC_ALLOWANCE} mm because KiCad measures round pads as polygons"),
        DruRule("JLC: PTH drill size", "hole_size", pth["min_drill"], pth["max_drill"], condition=pth_pad),
        DruRule("JLC: NPTH drill size", "hole_size", c["npth"]["min_drill"],
                condition="A.Type == 'Pad' && A.Pad_Type == 'NPTH, mechanical'"),
        DruRule("JLC: silkscreen to pads", "silk_clearance", cl["pad_to_silkscreen"],
                condition="A.Type == 'Pad' || B.Type == 'Pad'",
                why="measured to the solder-mask openings (KiCad reports 'Silkscreen clipped by solder mask')"),
    ]
    if ml:
        dru.append(DruRule("JLC: PTH hole to inner-layer copper", "hole_clearance", cl["inner_pth_pad_to_copper"],
                           condition=pth_pad, layer="inner"))
    if std:
        dru.append(DruRule(
            "JLC price: via holes under 0.3 mm need a 0.45 mm via", "via_diameter",
            via["standard_price_small_hole_min_diameter"],
            condition=f"A.Type == 'Via' && A.Hole < {via['standard_price_small_hole_limit']}mm",
            why="0.2/0.25 mm holes with a smaller via cost extra"))

    tracks = sorted({0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.8, 1.0} | ({tw} if not std else set()))
    vias = [(0.45, 0.2), (0.6, 0.3), (0.8, 0.4)] if std else [(min_via, min_drill), (0.45, 0.2), (0.6, 0.3), (0.8, 0.4)]
    summary = [
        ("Track width / clearance", f"{tw} mm"),
        ("Via drill / diameter", f"{min_drill} / {min_via} mm" + (" (0.45 mm via if the hole is under 0.3 mm)" if std else "")),
        ("Via annular ring", f"{via['min_annular']} mm"),
        ("PTH annular ring", f"{annular} mm"),
        ("PTH hole to copper", f"{pth_to_track} mm"),
        ("Hole to hole", f"{cl['via_hole_to_via_hole']} mm (vias), {cl['pad_hole_to_pad_hole']} mm (pads)"),
        ("Copper to board edge", f"{cl['copper_to_routed_edge']} mm routed ({cl['copper_to_vcut_edge']} mm for V-cut - not checked)"),
        ("Silkscreen", f"text {silk['min_text_height']} mm high, {silk['min_line_width']} mm thick; {cl['pad_to_silkscreen']} mm from pads"),
        ("Solder mask", f"1:1 expansion; bridges need {mask['min_bridge']} mm ({mask['min_bridge_black_white']} mm black/white)"),
    ]
    return Rules(board, dru, tracks, vias, summary)
