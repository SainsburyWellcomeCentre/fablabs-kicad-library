"""Write KiCad 10 files for a fab: the project template, and a stackup board for each stackup.

* The template (templates/<prefix>/) is the one new projects start from: house netclasses, the fab's
  design rules, the order jobset, and the fab's default stackup.
* A stackup board (fabs/<fab>/stackups/<n>-layer/<ID>.kicad_pcb, with its .kicad_pro and .kicad_dru)
  is what Board Setup -> Import Settings reads to move a board onto another stackup.
"""

from __future__ import annotations

import base64
import html
import json
import struct
import uuid
from pathlib import Path

from .data import FABS_DIR, FINISHES, REPO_ROOT, Data, Options, Rules, Stackup, rules_for
from .jobset import file_name as jobset_file_name
from .jobset import jobset_text

PCB_VERSION = 20260206          # KiCad 10 (kicad-cli re-saves it canonically afterwards)
SCH_VERSION = 20250114          # KiCad 9 schematic format; kicad-cli upgrades it

# Non-copper layers exactly as KiCad 10 writes them (id, name, type, user name).
TECH_LAYERS = [
    (9, "F.Adhes", "user", "F.Adhesive"), (11, "B.Adhes", "user", "B.Adhesive"),
    (13, "F.Paste", "user", None), (15, "B.Paste", "user", None),
    (5, "F.SilkS", "user", "F.Silkscreen"), (7, "B.SilkS", "user", "B.Silkscreen"),
    (1, "F.Mask", "user", None), (3, "B.Mask", "user", None),
    (17, "Dwgs.User", "user", "User.Drawings"), (19, "Cmts.User", "user", "User.Comments"),
    (21, "Eco1.User", "user", "User.Eco1"), (23, "Eco2.User", "user", "User.Eco2"),
    (25, "Edge.Cuts", "user", None), (27, "Margin", "user", None),
    (31, "F.CrtYd", "user", "F.Courtyard"), (29, "B.CrtYd", "user", "B.Courtyard"),
    (35, "F.Fab", "user", None), (33, "B.Fab", "user", None),
    (39, "User.1", "user", None), (41, "User.2", "user", None),
    (43, "User.3", "user", None), (45, "User.4", "user", None),
]


def copper_layers(n: int) -> list[tuple[int, str]]:
    """KiCad 10 copper layer ids: F.Cu 0, B.Cu 2, In1.Cu 4, In2.Cu 6, ..."""
    return [(0, "F.Cu")] + [(2 + 2 * i, f"In{i}.Cu") for i in range(1, n - 1)] + [(2, "B.Cu")]


def _n(x: float) -> str:
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return s or "0"


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _copper_names(n: int) -> list[str]:
    cu = copper_layers(n)
    return [cu[0][1]] + [name for _, name in cu[1:-1]] + [cu[-1][1]]


# --------------------------------------------------------------------------- names

def describe(d: Data, s: Stackup, o: Options) -> str:
    return (f"{d.name} {s.id}, {s.layers} layers, {s.thickness:g} mm, {s.copper_label()}, {o.finish}, "
            f"{o.profile} rules")


# The template's project files are board.kicad_pro etc. KiCad renames them to the new project's name;
# it doesn't touch <prefix>-order.kicad_jobset, because that doesn't start with "board".
TEMPLATE_NAME = "board"


def prefix(d: Data) -> str:
    return d.cfg.get("template_prefix", d.fab)


def template_title(d: Data) -> str:
    """The template's name in KiCad's New Project from Template dialog."""
    return f"{d.name} board"


def template_stackup(d: Data) -> Stackup:
    """The stackup new projects start with (fab.toml [template] stackup)."""
    sid = d.cfg.get("template", {}).get("stackup")
    if sid not in d.stackups:
        raise SystemExit(f"fabs/{d.fab}/fab.toml [template] stackup = {sid!r} is not one of {d.name}'s stackups")
    return d.stackups[sid]


def board_name(s: Stackup, o: Options) -> str:
    """A stackup board's file name (no extension): the stackup ID, then any options that aren't the defaults."""
    default = Options()
    extra = [v for v, base in ((o.profile, default.profile), (o.finish, default.finish), (o.mask, default.mask))
             if v != base]
    return "-".join([s.id, *extra])


def boards_dir(d: Data) -> Path:
    return FABS_DIR / d.fab / "stackups"


def board_path(d: Data, s: Stackup, o: Options, out_dir: Path | None = None) -> Path:
    """Where a stackup's board goes: fabs/<fab>/stackups/<n>-layer/<ID>.kicad_pcb."""
    return (out_dir or boards_dir(d)) / f"{s.layers}-layer" / f"{board_name(s, o)}.kicad_pcb"


# --------------------------------------------------------------------------- board

def stackup_sexpr(d: Data, s: Stackup, o: Options, indent: str = "\t\t") -> str:
    """The (stackup ...) node for the board's (setup ...) section."""
    mask = d.caps["soldermask"]
    names = _copper_names(s.layers)
    i1, i2 = indent + "\t", indent + "\t\t"
    out = [f"{indent}(stackup"]

    def layer(name: str, props: list[str]) -> None:
        out.append(f"{i1}(layer {_q(name)}")
        out.extend(f"{i2}{p}" for p in props)
        out.append(f"{i1})")

    layer("F.SilkS", ['(type "Top Silk Screen")'])
    layer("F.Paste", ['(type "Top Solder Paste")'])
    layer("F.Mask", ['(type "Top Solder Mask")', f"(thickness {_n(mask['thickness'])})",
                     f"(epsilon_r {_n(mask['epsilon_r'])})"])
    for k, name in enumerate(names):
        layer(name, ['(type "copper")', f"(thickness {_n(s.copper[k])})"])
        if k < len(s.dielectrics):
            diel = s.dielectrics[k]
            props = [f'(type "{diel.type}")']
            for p, (mat, t) in enumerate(diel.plies):
                m = d.material(mat, s.layers)
                if p:
                    props.append("addsublayer")
                label = m["laminate"] if mat == "core" else f"{m['laminate']} {mat}"   # e.g. "NP-155F 7628"
                props += [f"(thickness {_n(t)})", f"(material {_q(label)})",
                          f"(epsilon_r {_n(m['epsilon_r'])})", f"(loss_tangent {_n(m['loss_tangent'])})"]
            layer(f"dielectric {k + 1}", props)
    layer("B.Mask", ['(type "Bottom Solder Mask")', f"(thickness {_n(mask['thickness'])})",
                     f"(epsilon_r {_n(mask['epsilon_r'])})"])
    layer("B.Paste", ['(type "Bottom Solder Paste")'])
    layer("B.SilkS", ['(type "Bottom Silk Screen")'])
    out.append(f"{i1}(copper_finish {_q(FINISHES.get(o.finish, o.finish))})")
    out.append(f"{i1}(dielectric_constraints {'yes' if s.multilayer else 'no'})")
    out.append(f"{indent})")
    return "\n".join(out)


def board_thickness(d: Data, s: Stackup) -> float:
    return round(s.total(d.caps["soldermask"]["thickness"]), 4)


def board_text(d: Data, s: Stackup, o: Options, describe_stackup: bool = True) -> str:
    """The board. The template's title block doesn't name the stackup: Import Settings would leave it stale."""
    caps_file = f"fabs/{d.fab}/capabilities.toml"
    comments = ([f"\t\t(comment 1 {_q(describe(d, s, o))})",
                 f"\t\t(comment 2 {_q(f'Rules from {caps_file}, checked ' + d.caps['verified_on'])})"]
                if describe_stackup else [])
    lines = ["(kicad_pcb", f"\t(version {PCB_VERSION})", '\t(generator "fabstack")', '\t(generator_version "10.0")',
             "\t(general", f"\t\t(thickness {_n(board_thickness(d, s))})", "\t\t(legacy_teardrops no)", "\t)",
             '\t(paper "A4")',
             "\t(title_block",
             f"\t\t(company {_q(o.company)})",
             *comments,
             "\t)",
             "\t(layers"]
    for lid, name in copper_layers(s.layers):
        lines.append(f'\t\t({lid} {_q(name)} signal)')
    for lid, name, typ, user in TECH_LAYERS:
        lines.append(f"\t\t({lid} {_q(name)} {typ}" + (f" {_q(user)}" if user else "") + ")")
    lines += ["\t)", "\t(setup", stackup_sexpr(d, s, o),
              f"\t\t(pad_to_mask_clearance {_n(d.caps['soldermask']['expansion'])})",
              "\t\t(allow_soldermask_bridges_in_footprints no)",
              # Gerbers clip silkscreen at the solder-mask openings, as the fab does anyway
              "\t\t(pcbplotparams", "\t\t\t(subtractmaskfromsilk yes)", "\t\t)",
              "\t)", ")", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- project

NETCLASS_KEYS = {  # KiCad 10 netclass record (net_settings meta version 5)
    "bus_width": 12, "line_style": 0, "microvia_diameter": 0.3, "microvia_drill": 0.1,
    "pcb_color": "rgba(0, 0, 0, 0.000)", "schematic_color": "rgba(0, 0, 0, 0.000)",
    "tuning_profile": "", "wire_width": 6,
}
NETCLASSES = [  # house defaults, comfortably above JLC's limits (standard pricing)
    {"name": "Default", "priority": 2147483647, "clearance": 0.2, "track_width": 0.2,
     "via_diameter": 0.6, "via_drill": 0.3, "diff_pair_width": 0.2, "diff_pair_gap": 0.2, "diff_pair_via_gap": 0.25},
    {"name": "Power", "priority": 0, "clearance": 0.2, "track_width": 0.5,
     "via_diameter": 0.8, "via_drill": 0.4, "diff_pair_width": 0.2, "diff_pair_gap": 0.2, "diff_pair_via_gap": 0.25},
]
NETCLASS_PATTERNS = [{"netclass": "Power", "pattern": p} for p in ("GND", "GND*", "+*", "VBUS", "VIN*", "VCC*", "VDD*")]
# Standard schematic bus aliases (KiCad .kicad_pro schematic.bus_aliases).
BUS_ALIASES = {
    "CAN": ["CAN_H", "CAN_L"],
    "I2C": ["SCL", "SDA"],
    "I2S": ["BCLK", "LRCLK", "DIN", "DOUT"],
    "JTAG": ["TCK", "TMS", "TDI", "TDO", "NRST"],
    "RS485": ["A", "B"],
    "SPI": ["SCK", "MOSI", "MISO", "CS"],
    "SWD": ["SWCLK", "SWDIO", "NRST"],
    "UART": ["TX", "RX"],
    "UART_FC": ["TX", "RX", "RTS", "CTS"],
    "USB": ["D+", "D-"],
}


def netclass(c: dict) -> dict:
    return dict(sorted({**NETCLASS_KEYS, **c}.items()))


def netclasses_for(rules: Rules) -> list[dict]:
    """House netclasses (widened where heavy copper requires) plus stackup impedance presets."""
    tw, cl = rules.board["min_track_width"], rules.board["min_clearance"]
    out = []
    for c in NETCLASSES:
        c = dict(c)
        for k in ("clearance", "diff_pair_gap"):
            c[k] = max(c[k], cl)
        for k in ("track_width", "diff_pair_width"):
            c[k] = max(c[k], tw)
        out.append(netclass(c))
    for p in rules.impedance:
        is_diff = p.kind in ("DIFF", "DIFF_CPWG") and p.diff_pair_gap is not None
        out.append(netclass({
            "name": p.name,
            "priority": 1,
            "clearance": p.clearance,
            "track_width": p.track_width,
            "via_diameter": 0.6,
            "via_drill": 0.3,
            "diff_pair_width": p.track_width,
            "diff_pair_gap": p.diff_pair_gap if is_diff else max(0.2, cl),
            "diff_pair_via_gap": p.diff_pair_via_gap,
        }))
    return out


def text_variables(d: Data) -> dict:
    """The order step reads FAB. The stackup is not a variable: it is read from the board, which Import
    Settings changes (it doesn't touch text variables)."""
    return {"FAB": d.name}


def project_dict(d: Data, s: Stackup, o: Options, name: str, rules: Rules, drawing_sheet: str = "") -> dict:
    out = {
        "board": {"design_settings": {
            "defaults": {},
            "diff_pair_dimensions": [{"gap": 0.0, "via_gap": 0.0, "width": 0.0}],
            "drc_exclusions": [],
            "rule_severities": {"hole_to_hole": "error"},
            "rules": dict(sorted({"max_error": 0.005, "min_connection": 0.0, "min_groove_width": 0.0,
                                  "min_microvia_diameter": 0.2, "min_microvia_drill": 0.1,
                                  "min_resolved_spokes": 2,
                                  "allow_blind_buried_vias": False, "allow_microvias": False,
                                  "use_height_for_length_calcs": True, **rules.board}.items())),
            "track_widths": [0.0, *rules.track_widths],
            "via_dimensions": [{"diameter": 0.0, "drill": 0.0}] + [{"diameter": dia, "drill": dr} for dia, dr in rules.vias],
        }},
        "boards": [],
        "libraries": {"pinned_footprint_libs": [], "pinned_symbol_libs": []},
        "meta": {"filename": f"{name}.kicad_pro", "version": 3},
        "net_settings": {
            "classes": netclasses_for(rules),
            "meta": {"version": 5},
            "net_colors": None,
            "netclass_assignments": None,
            "netclass_patterns": NETCLASS_PATTERNS,
        },
        "pcbnew": {"page_layout_descr_file": drawing_sheet},
        "schematic": {
            "bus_aliases": dict(BUS_ALIASES),
            **({"page_layout_descr_file": drawing_sheet} if drawing_sheet else {}),
        },
        "sheets": [],
        "text_variables": text_variables(d),
    }
    return dict(sorted(out.items()))


# --------------------------------------------------------------------------- custom rules

def dru_text(d: Data, s: Stackup, o: Options, rules: Rules) -> str:
    out = ["(version 1)",
           f"# Design rules for {describe(d, s, o)}.",
           f"# Generated by tools/fabstack from fabs/{d.fab}/capabilities.toml ({d.caps['source']},",
           f"# checked {d.caps['verified_on']}). Rules named '{d.prefix}...' are replaced when fabstack is",
           "# re-applied; add your own rules with other names below them.",
           "#",
           "# KiCad lets a custom clearance rule override the netclass clearance, so pads get the fab's",
           "# minimum clearances whatever their netclass. Later rules win: for high-voltage nets add, below,",
           "#   (rule \"HV\" (constraint clearance (min 1.5mm)) (condition \"A.NetClass == 'HV' || B.NetClass == 'HV'\"))",
           ""]
    for r in rules.dru:
        if r.why:
            out.append(f"# {r.why}")
        out.append(f"(rule {_q(r.name)}")
        if r.severity:
            out.append(f"	(severity {r.severity})")
        if r.layer:
            out.append(f"\t(layer {r.layer})")
        if r.constraint == "assertion":
            out.append(f"\t(constraint assertion {_q(r.expression)})")
        else:
            parts = []
            if r.min is not None:
                parts.append(f"(min {_n(r.min)}mm)")
            if r.max is not None:
                parts.append(f"(max {_n(r.max)}mm)")
            out.append(f"\t(constraint {r.constraint} {' '.join(parts)})")
        if r.condition:
            out.append(f"\t(condition {_q(r.condition)}))")
        else:
            out[-1] += ")"
        out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------- schematic + template meta

def schematic_text(d: Data, o: Options) -> str:
    return "\n".join([
        "(kicad_sch", f"\t(version {SCH_VERSION})", '\t(generator "eeschema")', '\t(generator_version "9.0")',
        f'\t(uuid "{uuid.uuid5(uuid.NAMESPACE_URL, f"fabstack:{d.fab}:template")}")',   # stable: regenerating changes nothing
        '\t(paper "A4")',
        "\t(title_block", f"\t\t(company {_q(o.company)})", "\t)",
        "\t(lib_symbols)", "\t(sheet_instances", '\t\t(path "/"', '\t\t\t(page "1")', "\t\t)", "\t)",
        "\t(embedded_fonts no)", ")", ""])


# --------------------------------------------------------------------------- drawing sheet (title block + logo)

LOGO_PNG = REPO_ROOT / "docs" / "images" / "SWC_logo.png"
ICON_PNG = REPO_ROOT / "docs" / "images" / "SWC_icon.png"     # 64 x 64: New Project from Template shows it
DRAWING_SHEET = "swc.kicad_wks"
LOGO_HEIGHT = 9.0           # mm, in a 12 mm row above KiCad's default title block

# KiCad's default drawing sheet (common/drawing_sheet/drawing_sheet_default_description), unchanged;
# the logo gets a box of its own on top of the title block. Positions are mm from the bottom-right
# corner of the frame unless they name another corner.
_DEFAULT_SHEET = """\
  (rect (name "") (start 110 34) (end 2 2) (comment "rect around the title block"))
  (rect (name "") (start 0 0 ltcorner) (end 0 0) (repeat 2) (incrx 2) (incry 2))
  (line (name "") (start 50 2 ltcorner) (end 50 0 ltcorner) (repeat 30) (incrx 50))
  (tbtext "1" (name "") (pos 25 1 ltcorner) (font (size 1.3 1.3)) (repeat 100) (incrx 50))
  (line (name "") (start 50 2 lbcorner) (end 50 0 lbcorner) (repeat 30) (incrx 50))
  (tbtext "1" (name "") (pos 25 1 lbcorner) (font (size 1.3 1.3)) (repeat 100) (incrx 50))
  (line (name "") (start 0 50 ltcorner) (end 2 50 ltcorner) (repeat 30) (incry 50))
  (tbtext "A" (name "") (pos 1 25 ltcorner) (font (size 1.3 1.3)) (justify center) (repeat 100) (incry 50))
  (line (name "") (start 0 50 rtcorner) (end 2 50 rtcorner) (repeat 30) (incry 50))
  (tbtext "A" (name "") (pos 1 25 rtcorner) (font (size 1.3 1.3)) (justify center) (repeat 100) (incry 50))
  (tbtext "Date: ${ISSUE_DATE}" (name "") (pos 87 6.9))
  (line (name "") (start 110 5.5) (end 2 5.5))
  (tbtext "${KICAD_VERSION}" (name "") (pos 109 4.1) (comment "Kicad version"))
  (line (name "") (start 110 8.5) (end 2 8.5))
  (tbtext "Rev: ${REVISION}" (name "") (pos 24 6.9) (font bold))
  (tbtext "Size: ${PAPER}" (name "") (pos 109 6.9) (comment "Paper format name"))
  (tbtext "Id: ${#}/${##}" (name "") (pos 24 4.1) (comment "Sheet id"))
  (line (name "") (start 110 12.5) (end 2 12.5))
  (tbtext "Title: ${TITLE}" (name "") (pos 109 10.7) (font (size 2 2) bold italic))
  (tbtext "File: ${FILENAME}" (name "") (pos 109 14.3))
  (line (name "") (start 110 18.5) (end 2 18.5))
  (tbtext "Sheet: ${SHEETPATH}" (name "") (pos 109 17))
  (tbtext "${COMPANY}" (name "") (pos 109 20) (font bold) (comment "Company name"))
  (tbtext "${COMMENT1}" (name "") (pos 109 23) (comment "Comment 0"))
  (tbtext "${COMMENT2}" (name "") (pos 109 26) (comment "Comment 1"))
  (tbtext "${COMMENT3}" (name "") (pos 109 29) (comment "Comment 2"))
  (tbtext "${COMMENT4}" (name "") (pos 109 32) (comment "Comment 3"))
  (line (name "") (start 90 8.5) (end 90 5.5))
  (line (name "") (start 26 8.5) (end 26 2))
"""


def _png_size_mm(png: bytes) -> tuple[float, float]:
    """Width and height at scale 1, as KiCad sizes a bitmap: its pHYs resolution, else 300 ppi."""
    w, h = struct.unpack(">II", png[16:24])
    ppm = 300 / 0.0254
    i = 8
    while i < len(png):
        n, kind = struct.unpack(">I4s", png[i:i + 8])
        if kind == b"pHYs" and png[i + 16] == 1:        # unit: metre
            ppm = struct.unpack(">I", png[i + 8:i + 12])[0]
            break
        i += 12 + n
    return w / ppm * 1000, h / ppm * 1000


def drawing_sheet_text(logo: bytes | None = None) -> str:
    """The template's drawing sheet: KiCad's default title block with the SWC logo in a row above it.
    The logo is embedded, so a project made from the template needs nothing from the library."""
    logo = LOGO_PNG.read_bytes() if logo is None else logo
    _, h = _png_size_mm(logo)
    scale = LOGO_HEIGHT / h
    b64 = base64.b64encode(logo).decode("ascii")
    data = "\n".join(f'    "{b64[i:i + 76]}"' for i in range(0, len(b64), 76))
    return f"""(kicad_wks (version 20231118) (generator "fabstack") (generator_version "10.0")
  (setup (textsize 1.5 1.5) (linewidth 0.15) (textlinewidth 0.15)
    (left_margin 10) (right_margin 10) (top_margin 10) (bottom_margin 10))
{_DEFAULT_SHEET}  (rect (name "") (start 110 46) (end 2 34) (comment "logo row"))
  (bitmap (name "") (pos 56 40) (scale {_n(scale)})
   (data
{data}
  ))
)
"""


# What to tick in Board Setup -> Import Settings to take a stackup board's settings.
IMPORT_OPTIONS = ["Board layers and physical stackup", "Solder mask/paste defaults", "Design rule constraints",
                  "Predefined track & via dimensions", "Net classes", "Custom rules", "Violation severities"]


def info_html(d: Data, s: Stackup, o: Options, rules: Rules) -> str:
    """meta/info.html: what KiCad's New Project from Template dialog shows."""
    rows = []
    for k, name in enumerate(_copper_names(s.layers)):
        rows.append(f"<tr><td>{name}</td><td>copper</td><td>{_n(s.copper[k])}</td></tr>")
        if k < len(s.dielectrics):
            diel = s.dielectrics[k]
            mats = " + ".join(m for m, _ in diel.plies)
            rows.append(f"<tr><td></td><td>{diel.type} ({mats})</td><td>{_n(diel.thickness)}</td></tr>")
    rule_rows = "".join(f"<tr><td>{html.escape(a)}</td><td>{html.escape(b)}</td></tr>" for a, b in rules.summary)
    imp_section = ""
    if rules.impedance:
        imp_rows = "".join(
            f"<tr><td><code>{html.escape(p.name)}</code></td>"
            f"<td>{p.target_ohms:g} &Omega; {html.escape(p.kind)}</td>"
            f"<td>{p.track_width:.3f}</td>"
            f"<td>{f'{p.diff_pair_gap:.2f}' if p.diff_pair_gap is not None else '&mdash;'}</td>"
            f"<td>{p.clearance:.2f}</td>"
            f"<td>{html.escape(p.description)}</td></tr>"
            for p in rules.impedance
        )
        imp_section = (
            "\n    <h3>Impedance netclasses (L1 ref L2)</h3>\n"
            '    <table border="1" cellpadding="3">\n'
            "      <tr><th>Netclass</th><th>Target</th><th>Width (mm)</th><th>Pair gap (mm)</th>"
            "<th>Clearance (mm)</th><th>Use</th></tr>\n"
            f"      {imp_rows}\n"
            "    </table>\n"
            "    <p>Assign nets manually in Board Setup &rarr; Net Classes. "
            "For <code>*_CPWG</code> presets, clearance is the coplanar gap to adjacent ground pour.</p>"
        )
    laminate = d.material_set(s.layers)
    src = d.sources.get(s.source, {})
    when = src.get("fetched_on") or src.get("verified_on") or ""
    boards = f"fabs/{d.fab}/stackups"
    copper = f"{s.copper_label()} copper"
    summary = (f"{d.name}'s design rules, our netclasses and a jobset for the order files. Starts as {s.id} "
               f"({s.layers} layers, {s.thickness:g} mm, {copper}); for another stackup use "
               f"Board Setup > Import Settings with a board from {boards}/.")
    alias_rows = "".join(
        f"<tr><td><code>{{{html.escape(name)}}}</code></td><td><code>{html.escape(' '.join(members))}</code></td></tr>"
        for name, members in BUS_ALIASES.items()
    )
    return f"""<html>
  <head>
    <title>{html.escape(template_title(d))}</title>
    <meta name="description" content="{html.escape(summary)}">
  </head>
  <body>
    <h1>{html.escape(template_title(d))}</h1>
    <p>{html.escape(d.name)}'s design rules ({o.profile}), {o.finish}, our netclasses, and a jobset that makes
       the order files. It starts with stackup <b>{html.escape(s.id)}</b>: {s.layers} layers, {s.thickness:g} mm,
       {html.escape(copper)}{f", {html.escape(d.name)}'s default" if s.default else ""}.</p>
    <h3>Another stackup or layer count</h3>
    <p>In the PCB editor: <b>File &rarr; Board Setup &rarr; Import Settings&hellip;</b>, choose
       <code>{boards}/&lt;layers&gt;-layer/&lt;stackup ID&gt;.kicad_pcb</code> in the library, tick
       {html.escape(", ".join(IMPORT_OPTIONS))}, and click <b>Import Settings</b>.</p>
    <h3>Stackup {html.escape(s.id)}</h3>
    <table border="1" cellpadding="3">
      <tr><th>Layer</th><th>Type</th><th>mm</th></tr>
      {''.join(rows)}
    </table>
    <p>Laminate {html.escape(laminate)}; finished thickness {board_thickness(d, s):g} mm with solder mask.</p>
    <h3>Design rules</h3>
    <table border="1" cellpadding="3">{rule_rows}</table>{imp_section}
    <h3>Schematic bus aliases</h3>
    <table border="1" cellpadding="3">
      <tr><th>Alias</th><th>Members</th></tr>
      {alias_rows}
    </table>
    <p>Order files: open <b>{html.escape(jobset_file_name(d))}</b> in the project and click Generate.</p>
    <p>From <a href="{d.caps['source']}">{html.escape(d.name)}'s capabilities</a> (checked {d.caps['verified_on']})
       and <a href="{d.stack_cfg['source']}">stackups</a>{f' ({html.escape(when)})' if when else ''}.
       Generated by tools/fabstack in the FabLabs KiCad library.</p>
  </body>
</html>
"""


# --------------------------------------------------------------------------- the template and the stackup boards

def _project_json(d: Data, s: Stackup, o: Options, name: str, rules: Rules, drawing_sheet: str = "") -> str:
    return json.dumps(project_dict(d, s, o, name, rules, drawing_sheet), indent=2) + "\n"


def template_files(d: Data, s: Stackup, o: Options, name: str | None = None) -> dict[str, str]:
    name = name or TEMPLATE_NAME
    rules = rules_for(d, s, o)
    return {
        f"{name}.kicad_pcb": board_text(d, s, o, describe_stackup=False),
        f"{name}.kicad_pro": _project_json(d, s, o, name, rules, DRAWING_SHEET),
        f"{name}.kicad_dru": dru_text(d, s, o, rules),
        f"{name}.kicad_sch": schematic_text(d, o),
        DRAWING_SHEET: drawing_sheet_text(),
        jobset_file_name(d): jobset_text(d),
        "meta/info.html": info_html(d, s, o, rules),
    }


def write_template(d: Data, s: Stackup, o: Options, out_dir: Path, folder_name: str | None = None,
                   name: str | None = None) -> Path:
    """A project template (also the starting point of the boards the checks and tests build)."""
    folder = out_dir / (folder_name or prefix(d))
    (folder / "meta").mkdir(parents=True, exist_ok=True)
    for rel, text in template_files(d, s, o, name).items():
        (folder / rel).write_text(text, encoding="utf-8", newline="\n")
    (folder / "meta" / "icon.png").write_bytes(ICON_PNG.read_bytes())
    return folder


def board_files(d: Data, s: Stackup, o: Options) -> dict[str, str]:
    """A stackup board: what Import Settings reads (it needs the .kicad_pro next to the board)."""
    name = board_name(s, o)
    rules = rules_for(d, s, o)
    return {
        f"{name}.kicad_pcb": board_text(d, s, o),
        f"{name}.kicad_pro": _project_json(d, s, o, name, rules),
        f"{name}.kicad_dru": dru_text(d, s, o, rules),
    }


def write_board(d: Data, s: Stackup, o: Options, out_dir: Path | None = None) -> Path:
    pcb = board_path(d, s, o, out_dir)
    pcb.parent.mkdir(parents=True, exist_ok=True)
    for rel, text in board_files(d, s, o).items():
        (pcb.parent / rel).write_text(text, encoding="utf-8", newline="\n")
    return pcb
