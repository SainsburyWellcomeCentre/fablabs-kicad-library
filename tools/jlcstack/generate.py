"""Write KiCad 10 files for a JLCPCB stackup: board, project, custom rules, schematic, template info."""

from __future__ import annotations

import html
import json
import uuid
from pathlib import Path

from .data import FINISHES, Data, Options, Rules, Stackup, rules_for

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


# --------------------------------------------------------------------------- board

def stackup_sexpr(d: Data, s: Stackup, o: Options, indent: str = "\t\t") -> str:
    """The (stackup ...) node for the board's (setup ...) section."""
    mask = d.caps["soldermask"]
    outer, inner = d.copper_mm(o.outer_oz, False), d.copper_mm(o.inner_oz, True)
    cu = copper_layers(s.layers)
    order = [cu[0][1]] + [name for _, name in cu[1:-1]] + [cu[-1][1]]
    i1, i2 = indent + "\t", indent + "\t\t"
    out = [f"{indent}(stackup"]

    def layer(name: str, props: list[str]) -> None:
        out.append(f"{i1}(layer {_q(name)}")
        out.extend(f"{i2}{p}" for p in props)
        out.append(f"{i1})")

    layer("F.SilkS", ['(type "Top Silk Screen")'])
    layer("F.Paste", ['(type "Top Solder Paste")'])
    layer("F.Mask", ['(type "Top Solder Mask")', f"(thickness {_n(mask['thickness'])})"])
    for k, name in enumerate(order):
        layer(name, ['(type "copper")', f"(thickness {_n(outer if k in (0, len(order) - 1) else inner)})"])
        if k < len(s.dielectrics):
            diel = s.dielectrics[k]
            props = [f'(type "{diel.type}")']
            for p, (mat, t) in enumerate(diel.plies):
                m = d.material(mat)
                if p:
                    props.append("addsublayer")
                props += [f"(thickness {_n(t)})", f'(material {_q("FR4" if mat == "core" else mat)})',
                          f"(epsilon_r {_n(m['epsilon_r'])})", f"(loss_tangent {_n(m['loss_tangent'])})"]
            layer(f"dielectric {k + 1}", props)
    layer("B.Mask", ['(type "Bottom Solder Mask")', f"(thickness {_n(mask['thickness'])})"])
    layer("B.Paste", ['(type "Bottom Solder Paste")'])
    layer("B.SilkS", ['(type "Bottom Silk Screen")'])
    out.append(f"{i1}(copper_finish {_q(FINISHES.get(o.finish, o.finish))})")
    out.append(f"{i1}(dielectric_constraints {'yes' if s.layers > 2 else 'no'})")
    out.append(f"{indent})")
    return "\n".join(out)


def board_thickness(d: Data, s: Stackup, o: Options) -> float:
    return round(s.total(d.copper_mm(o.outer_oz, False), d.copper_mm(o.inner_oz, True),
                         d.caps["soldermask"]["thickness"]), 4)


def describe(s: Stackup, o: Options) -> str:
    cu = f"{o.outer_oz:g} oz outer" + (f" / {o.inner_oz:g} oz inner" if s.layers > 2 else "")
    return f"JLCPCB {s.id}, {s.layers} layers, {s.thickness:g} mm, {cu}, {o.finish}, {o.profile} rules"


def board_text(d: Data, s: Stackup, o: Options) -> str:
    lines = ["(kicad_pcb", f"\t(version {PCB_VERSION})", '\t(generator "jlcstack")', '\t(generator_version "10.0")',
             "\t(general", f"\t\t(thickness {_n(board_thickness(d, s, o))})", "\t\t(legacy_teardrops no)", "\t)",
             '\t(paper "A4")',
             "\t(title_block",
             f"\t\t(company {_q(o.company)})",
             f"\t\t(comment 1 {_q(describe(s, o))})",
             f"\t\t(comment 2 {_q('Rules from jlcpcb/capabilities.toml, checked ' + d.caps['verified_on'])})",
             "\t)",
             "\t(layers"]
    for lid, name in copper_layers(s.layers):
        lines.append(f'\t\t({lid} {_q(name)} signal)')
    for lid, name, typ, user in TECH_LAYERS:
        lines.append(f"\t\t({lid} {_q(name)} {typ}" + (f" {_q(user)}" if user else "") + ")")
    lines += ["\t)", "\t(setup", stackup_sexpr(d, s, o),
              f"\t\t(pad_to_mask_clearance {_n(d.caps['soldermask']['expansion'])})",
              "\t\t(allow_soldermask_bridges_in_footprints no)",
              # Gerbers clip silkscreen at the solder-mask openings, as JLC does anyway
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


def netclass(c: dict) -> dict:
    return dict(sorted({**NETCLASS_KEYS, **c}.items()))


def project_dict(d: Data, s: Stackup, o: Options, name: str, rules: Rules) -> dict:
    return {
        "board": {"design_settings": {
            "defaults": {},
            "diff_pair_dimensions": [{"gap": 0.0, "via_gap": 0.0, "width": 0.0}],
            "drc_exclusions": [],
            "rule_severities": {"hole_to_hole": "error"},
            "rules": dict(sorted({"max_error": 0.005, "min_connection": 0.0, "min_groove_width": 0.0,
                                  "min_microvia_diameter": 0.2, "min_microvia_drill": 0.1,
                                  "min_resolved_spokes": 2, "solder_mask_min_width": 0.0,
                                  "allow_blind_buried_vias": False, "allow_microvias": False,
                                  "use_height_for_length_calcs": True, **rules.board}.items())),
            "track_widths": [0.0, *rules.track_widths],
            "via_dimensions": [{"diameter": 0.0, "drill": 0.0}] + [{"diameter": dia, "drill": dr} for dia, dr in rules.vias],
        }},
        "boards": [],
        "libraries": {"pinned_footprint_libs": [], "pinned_symbol_libs": []},
        "meta": {"filename": f"{name}.kicad_pro", "version": 3},
        "net_settings": {
            "classes": [netclass(c) for c in NETCLASSES],
            "meta": {"version": 5},
            "net_colors": None,
            "netclass_assignments": None,
            "netclass_patterns": NETCLASS_PATTERNS,
        },
        "pcbnew": {"page_layout_descr_file": ""},
        "sheets": [],
        "text_variables": {"JLC_STACKUP": s.id},
    }


# --------------------------------------------------------------------------- custom rules

def dru_text(d: Data, s: Stackup, o: Options, rules: Rules) -> str:
    out = ["(version 1)",
           f"# Design rules for {describe(s, o)}.",
           f"# Generated by tools/jlcstack from jlcpcb/capabilities.toml ({d.caps['source']},",
           f"# checked {d.caps['verified_on']}). Rules named 'JLC...' are replaced when jlcstack is",
           "# re-applied; add your own rules with other names below them.",
           ""]
    for r in rules.dru:
        parts = []
        if r.min is not None:
            parts.append(f"(min {_n(r.min)}mm)")
        if r.max is not None:
            parts.append(f"(max {_n(r.max)}mm)")
        if r.why:
            out.append(f"# {r.why}")
        out.append(f"(rule {_q(r.name)}")
        if r.layer:
            out.append(f"\t(layer {r.layer})")
        out.append(f"\t(constraint {r.constraint} {' '.join(parts)})")
        if r.condition:
            out.append(f"\t(condition {_q(r.condition)}))")
        else:
            out[-1] += ")"
        out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------- schematic + template meta

def schematic_text(s: Stackup, o: Options) -> str:
    return "\n".join([
        "(kicad_sch", f"\t(version {SCH_VERSION})", '\t(generator "eeschema")', '\t(generator_version "9.0")',
        f'\t(uuid "{uuid.uuid5(uuid.NAMESPACE_URL, "jlcstack:" + s.id)}")',   # stable: regenerating changes nothing
        '\t(paper "A4")',
        "\t(title_block", f"\t\t(company {_q(o.company)})", f"\t\t(comment 1 {_q(describe(s, o))})", "\t)",
        "\t(lib_symbols)", "\t(sheet_instances", '\t\t(path "/"', '\t\t\t(page "1")', "\t\t)", "\t)",
        "\t(embedded_fonts no)", ")", ""])


def info_html(d: Data, s: Stackup, o: Options, rules: Rules) -> str:
    outer, inner = d.copper_mm(o.outer_oz, False), d.copper_mm(o.inner_oz, True)
    rows = []
    cu = copper_layers(s.layers)
    names = [cu[0][1]] + [n for _, n in cu[1:-1]] + [cu[-1][1]]
    for k, name in enumerate(names):
        rows.append(f"<tr><td>{name}</td><td>copper</td><td>{_n(outer if k in (0, len(names) - 1) else inner)}</td></tr>")
        if k < len(s.dielectrics):
            diel = s.dielectrics[k]
            mats = " + ".join(m for m, _ in diel.plies)
            rows.append(f"<tr><td></td><td>{diel.type} ({mats})</td><td>{_n(diel.thickness)}</td></tr>")
    rule_rows = "".join(f"<tr><td>{html.escape(a)}</td><td>{html.escape(b)}</td></tr>" for a, b in rules.summary)
    note = ("<p><b>Derived stackup:</b> JLCPCB publishes no 2-layer stackup; this is one FR-4 core.</p>"
            if s.derived else f"<p>Order the board with stackup <b>{s.id}</b> (Impedance control &rarr; specified stackup).</p>")
    return f"""<html>
  <head><title>JLCPCB {html.escape(s.id)}</title></head>
  <body>
    <h1>JLCPCB {html.escape(s.id)}</h1>
    <h2>{s.layers} layers, {s.thickness:g} mm, {o.finish}, {o.profile} design rules</h2>
    {note}
    <table border="1" cellpadding="3">
      <tr><th>Layer</th><th>Type</th><th>mm</th></tr>
      {''.join(rows)}
    </table>
    <h3>Design rules</h3>
    <table border="1" cellpadding="3">{rule_rows}</table>
    <p>From <a href="{d.caps['source']}">JLCPCB's capabilities</a> and
       <a href="{d.stack_cfg['source']}">stackups</a>, checked {d.caps['verified_on']}.
       Generated by tools/jlcstack in the FabLabs KiCad library.</p>
  </body>
</html>
"""


# --------------------------------------------------------------------------- template folder

def write_template(d: Data, s: Stackup, o: Options, out_dir: Path, name: str | None = None) -> Path:
    name = name or s.id
    folder = out_dir / name
    (folder / "meta").mkdir(parents=True, exist_ok=True)
    rules = rules_for(d, s, o)
    files = {
        f"{name}.kicad_pcb": board_text(d, s, o),
        f"{name}.kicad_pro": json.dumps(project_dict(d, s, o, name, rules), indent=2) + "\n",
        f"{name}.kicad_dru": dru_text(d, s, o, rules),
        f"{name}.kicad_sch": schematic_text(s, o),
        "meta/info.html": info_html(d, s, o, rules),
    }
    for rel, text in files.items():
        (folder / rel).write_text(text, encoding="utf-8", newline="\n")
    return folder
