"""A fab's data (fabs/<fab>/*.toml) and the KiCad design rules derived from it."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
FABS_DIR = REPO_ROOT / "fabs"
DEFAULT_FAB = "jlcpcb"

PROFILES = ("standard", "minimum")
MASK_COLOURS = ("green", "red", "yellow", "blue", "purple", "black", "white")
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
    thickness: float                           # nominal (what you order)
    outer_oz: float
    inner_oz: float
    copper: list[float]                        # finished copper thickness, top to bottom (mm)
    dielectrics: list[Dielectric]
    derived: bool = False                      # not published by the fab (2-layer boards)
    default: bool = False                      # the fab's stackup when you ask for none
    note: str = ""
    source: str = ""                           # file it came from

    @property
    def multilayer(self) -> bool:
        return self.layers > 2

    def total(self, mask: float = 0.0) -> float:
        return sum(self.copper) + sum(d.thickness for d in self.dielectrics) + 2 * mask

    def copper_label(self) -> str:
        return f"{self.outer_oz:g} oz" + (f" / {self.inner_oz:g} oz" if self.multilayer else "")


@dataclass
class Options:
    profile: str = "standard"
    finish: str = "ENIG"
    mask: str = "green"
    company: str = "Sainsbury Wellcome Centre"


@dataclass
class Data:
    fab: str
    cfg: dict                                  # fab.toml
    caps: dict                                 # capabilities.toml
    stack_cfg: dict                            # stackups.toml (materials, copper, hand-written stackups)
    stackups: dict[str, Stackup] = field(default_factory=dict)
    sources: dict[str, dict] = field(default_factory=dict)   # file name -> its top-level keys (source, dates)
    rotations: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.cfg.get("name", self.fab)

    @property
    def prefix(self) -> str:
        return self.cfg.get("rule_prefix", self.name)

    def material_set(self, layers: int) -> str:
        for name, spec in self.stack_cfg["materials"].items():
            if spec.get("min_layers", 0) <= layers <= spec.get("max_layers", 999):
                return name
        raise KeyError(f"no material set covers {layers} layers")

    def material(self, name: str, layers: int) -> dict:
        """Dielectric constant etc. of `name` (a glass style such as 7628, or "core") on a board of `layers`."""
        sets = self.stack_cfg["materials"]
        chosen = self.material_set(layers)
        for set_name in (chosen, *sets.get(chosen, {}).get("fallback", [])):
            m = sets[set_name].get(name)
            if isinstance(m, dict):
                return {**m, "laminate": set_name}
        raise KeyError(f"material {name!r} is not in {chosen} (fabs/{self.fab}/stackups.toml)")

    def copper_mm(self, oz: float) -> float:
        table = self.stack_cfg["copper"]["outer_mm"]
        key = f"{oz:g}"
        if key not in table:
            raise ValueError(f"no finished thickness for {oz:g} oz copper in stackups.toml [copper]")
        return table[key]


def _stackup(s: dict, source: str) -> Stackup:
    return Stackup(
        s["id"], s["layers"], float(s["thickness"]), float(s["outer_oz"]), float(s["inner_oz"]),
        [float(c) for c in s["copper"]],
        [Dielectric(x["type"], [(str(m), float(t)) for m, t in x["plies"]]) for x in s["dielectrics"]],
        s.get("derived", False), s.get("default", False), s.get("note", ""), source)


def two_layer_stackups(d: Data) -> list[Stackup]:
    """2-layer boards are one FR-4 core; the fab publishes no stackup, so they are derived."""
    spec = d.stack_cfg.get("two_layer")
    if not spec:
        return []
    out = []
    for th in spec["thicknesses"]:
        for oz in spec["outer_oz"]:
            cu = d.copper_mm(oz)
            core = round(th - 2 * cu, 4)
            sid = spec["id_format"].format(thickness=f"{th:.1f}", oz=f"{oz:g}")
            out.append(Stackup(sid, 2, th, oz, 0, [cu, cu], [Dielectric("core", [("core", core)])],
                               derived=True, note=spec.get("note", ""), source="stackups.toml"))
    return out


def load(fab: str = DEFAULT_FAB, fabs_dir: Path = FABS_DIR) -> Data:
    folder = fabs_dir / fab
    if not folder.is_dir():
        known = ", ".join(sorted(p.name for p in fabs_dir.iterdir() if p.is_dir())) if fabs_dir.is_dir() else "none"
        raise SystemExit(f"unknown fab {fab!r} (known: {known})")

    def read(name: str, required: bool = True) -> dict:
        path = folder / name
        if not path.exists():
            if required:
                raise SystemExit(f"{path} is missing")
            return {}
        with open(path, "rb") as f:
            return tomllib.load(f)

    d = Data(fab, read("fab.toml"), read("capabilities.toml"), read("stackups.toml"))
    d.rotations = read("rotations.toml", required=False)
    d.sources["stackups.toml"] = {k: v for k, v in d.stack_cfg.items() if not isinstance(v, (dict, list))}
    for s in two_layer_stackups(d):
        d.stackups[s.id] = s
    for s in d.stack_cfg.get("stackup", []):
        d.stackups[s["id"]] = _stackup(s, "stackups.toml")
    for path in sorted(folder.glob("stackups-*.toml")):
        extra = read(path.name)
        d.sources[path.name] = {k: v for k, v in extra.items() if not isinstance(v, (dict, list))}
        for s in extra.get("stackup", []):
            d.stackups.setdefault(s["id"], _stackup(s, path.name))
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
    expression: str = ""            # for `assertion` constraints
    severity: str = ""              # "" = error (KiCad's default for rules); "warning" for advice


@dataclass
class Rules:
    board: dict                     # .kicad_pro board.design_settings.rules
    dru: list[DruRule]
    track_widths: list[float]
    vias: list[tuple[float, float]] # (diameter, drill)
    summary: list[tuple[str, str]]  # human-readable (rule, value) pairs
    impedance: list = field(default_factory=list)   # list[ImpedancePreset] for L1 ref L2


def rules_for(d: Data, s: Stackup, o: Options) -> Rules:
    if o.profile not in PROFILES:
        raise ValueError(f"profile must be one of {PROFILES}")
    if o.mask not in MASK_COLOURS:
        raise ValueError(f"mask colour must be one of {MASK_COLOURS}")
    c = d.caps
    ml = s.multilayer
    if s.outer_oz not in (1, 2):
        raise ValueError(f"{s.id}: rules are only defined for 1 oz and 2 oz outer copper")
    std = o.profile == "standard"
    heavy = s.outer_oz == 2
    P = d.prefix
    tw = c["trace"][f"width_{'multilayer' if ml else '2layer'}_{'2oz' if heavy else '1oz'}"]
    via, pth, npth, cl, silk, mask = c["via"], c["pth"], c["npth"], c["clearance"], c["silkscreen"], c["soldermask"]
    pads, slots, cast = c["pads"], c["slots"], c["castellated"]
    plated_slot = slots[f"plated_min_width_{'multilayer' if ml else '2layer'}"]

    if std:
        min_drill = via["standard_price_min_drill"]
        min_via = round(via["standard_price_small_hole_limit"] + 2 * via["min_annular"], 4)
    else:
        thin = s.thickness <= via["thin_board_max_thickness"] and o.finish in via["thin_board_finishes"]
        min_drill = via["thin_board_min_drill"] if thin else via["min_drill"]
        min_via = via["thin_board_min_diameter"] if thin else via["min_diameter"]
    if heavy:
        annular = pth["annular_2oz"]
    elif ml:
        annular = pth["annular_multilayer_1oz_recommended" if std else "annular_multilayer_1oz_min"]
    else:
        annular = pth["annular_2layer_1oz_recommended" if std else "annular_2layer_1oz_min"]
    pth_to_track = cl["pth_hole_to_track_recommended" if std else "pth_hole_to_track_min"]
    if heavy:
        bridge = mask["min_bridge_2oz"]
    else:
        bridge = mask["min_bridge_black_white" if o.mask in ("black", "white") else "min_bridge"]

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
        # KiCad's board-level silk clearance only checks silk against other silk, which the fab doesn't
        # care about, so it stays at KiCad's default. Silk to pads is the custom rule below.
        "min_silk_clearance": 0.0,
        "solder_mask_clearance": mask["expansion"],
        "solder_mask_to_copper_clearance": cl["mask_opening_to_track"],
        # Mask dams narrower than the fab can make are merged into one opening in the Gerbers.
        "solder_mask_min_width": bridge,
    }

    pad_pad = "A.Type == 'Pad' && B.Type == 'Pad'"
    pth_pad = "A.Type == 'Pad' && A.Pad_Type == 'Through-hole'"
    npth_pad = "A.Type == 'Pad' && A.Pad_Type == 'NPTH, mechanical'"
    slot = "A.Hole_Size_X != A.Hole_Size_Y"
    castellated = "A.Type == 'Pad' && A.Fabrication_Property == 'Castellated pad'"
    bga = "A.Fabrication_Property == 'BGA pad'"
    dru = [
        DruRule(f"{P}: pad hole to pad hole", "hole_to_hole", cl["pad_hole_to_pad_hole"], condition=pad_pad),
        DruRule(f"{P}: pad to pad", "clearance", max(cl["smd_pad_to_pad"], tw), condition=pad_pad,
                why="different-net pads (overrides the netclass clearance for pads, like every clearance rule here)"),
        DruRule(f"{P}: PTH hole to copper", "hole_clearance", pth_to_track, condition=pth_pad),
        DruRule(f"{P}: PTH annular ring", "annular_width", round(annular - ARC_ALLOWANCE, 4), condition=pth_pad,
                why=f"{d.name}: {annular} mm, less {ARC_ALLOWANCE} mm because KiCad measures round pads as polygons"),
        DruRule(f"{P}: PTH drill size", "hole_size", pth["min_drill"], pth["max_drill"], condition=pth_pad),
        DruRule(f"{P}: plated slot width", "hole_size", plated_slot,
                condition=f"{pth_pad} && {slot}", why="KiCad checks a slot's narrow side against the minimum"),
        DruRule(f"{P}: NPTH drill size", "hole_size", npth["min_drill"], condition=npth_pad),
        DruRule(f"{P}: NPTH slot width", "hole_size", slots["npth_min_width"], condition=f"{npth_pad} && {slot}"),
        DruRule(f"{P}: castellated hole size", "hole_size", cast["min_hole"], condition=castellated),
        DruRule(f"{P}: castellated hole to hole", "hole_to_hole", cast["min_hole_to_hole"],
                condition=f"{castellated} && B.Type == 'Pad' && B.Fabrication_Property == 'Castellated pad'"),
        DruRule(f"{P}: SMD pad size", "assertion",
                condition=f"A.Type == 'Pad' && A.Pad_Type == 'SMD' && !({bga})",
                expression=f"A.Size_X >= {pads['smd_min_size']}mm && A.Size_Y >= {pads['smd_min_size']}mm",
                severity="warning",
                why=f"{d.name} lists {pads['smd_min_size']} x {pads['smd_min_size']} mm as the smallest SMD pad; "
                    "finer-pitch parts (0.4 mm QFN) are usually made, so this is a warning"),
        DruRule(f"{P}: BGA pad size", "assertion", condition=f"A.Type == 'Pad' && {bga}",
                expression=f"A.Size_X >= {pads['bga_min_diameter']}mm && A.Size_Y >= {pads['bga_min_diameter']}mm",
                why=f"BGA pads at least {pads['bga_min_diameter']} mm ({pads['bga_enig_below']} mm and below need ENIG)"),
        DruRule(f"{P}: silkscreen to pads", "silk_clearance", cl["pad_to_silkscreen"],
                condition="A.Type == 'Pad' || B.Type == 'Pad'",
                why="measured to the solder-mask openings (KiCad reports 'Silkscreen clipped by solder mask')"),
    ]
    track_like = "(B.Type == 'Track' || B.Type == 'Arc' || B.Type == 'Via')"
    bga_rule = ml and not heavy                # BGA pads may sit closer to tracks on multilayer boards
    dru.append(DruRule(f"{P}: pad to track", "clearance", max(cl["pad_to_track_1oz"], tw),
                       condition=f"A.Type == 'Pad'{f' && !({bga})' if bga_rule else ''} && {track_like}",
                       why="tracks and vias near pads (the netclass clearance still sets track-to-track spacing)"))
    if bga_rule:
        dru.append(DruRule(f"{P}: BGA pad to track", "clearance", pads["bga_pad_to_track_multilayer"],
                           condition=f"A.Type == 'Pad' && {bga} && {track_like}",
                           why="BGA fan-out on multilayer boards"))
    if ml:
        dru.append(DruRule(f"{P}: PTH hole to inner-layer copper", "hole_clearance", cl["inner_pth_pad_to_copper"],
                           condition=pth_pad, layer="inner"))
    if std:
        dru.append(DruRule(
            f"{P} price: via holes under {via['standard_price_small_hole_limit']} mm need a "
            f"{via['standard_price_small_hole_min_diameter']} mm via", "via_diameter",
            via["standard_price_small_hole_min_diameter"],
            condition=f"A.Type == 'Via' && A.Hole < {via['standard_price_small_hole_limit']}mm",
            why="smaller vias on these holes cost extra"))

    tracks = sorted({0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.8, 1.0} | ({tw} if not std else set()))
    tracks = [t for t in tracks if t >= tw]
    vias = [(0.45, 0.2), (0.6, 0.3), (0.8, 0.4)] if std else [(min_via, min_drill), (0.45, 0.2), (0.6, 0.3), (0.8, 0.4)]
    summary = [
        ("Track width / clearance", f"{tw} mm"),
        ("Pad clearances", f"pad to pad {max(cl['smd_pad_to_pad'], tw)} mm, pad to track {max(cl['pad_to_track_1oz'], tw)} mm"
                           + (f" (BGA {pads['bga_pad_to_track_multilayer']} mm)" if ml and not heavy else "")),
        ("Via drill / diameter", f"{min_drill} / {min_via} mm" + (
            f" ({via['standard_price_small_hole_min_diameter']} mm via if the hole is under "
            f"{via['standard_price_small_hole_limit']} mm)" if std else "")),
        ("Via annular ring", f"{via['min_annular']} mm"),
        ("PTH annular ring", f"{annular} mm"),
        ("PTH hole to copper", f"{pth_to_track} mm"),
        ("Hole to hole", f"{cl['via_hole_to_via_hole']} mm (vias), {cl['pad_hole_to_pad_hole']} mm (pads)"),
        ("Slots", f"plated {plated_slot} mm, non-plated {slots['npth_min_width']} mm wide or more"),
        ("Copper to board edge", f"{cl['copper_to_routed_edge']} mm routed ({cl['copper_to_vcut_edge']} mm for V-cut - not checked)"),
        ("Pads", f"SMD {pads['smd_min_size']} mm, BGA {pads['bga_min_diameter']} mm or larger; "
                 f"castellated holes {cast['min_hole']} mm"),
        ("Silkscreen", f"text {silk['min_text_height']} mm high, {silk['min_line_width']} mm thick; {cl['pad_to_silkscreen']} mm from pads"),
        ("Solder mask", f"1:1 expansion; dams {bridge} mm ({o.mask}{', 2 oz' if heavy else ''})"),
    ]
    from .impedance import presets_for
    impedance = presets_for(d, s, tw)
    return Rules(board, dru, tracks, vias, summary, impedance)
