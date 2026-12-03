"""Write KiCad 10 files for a fab stackup: board, project, custom rules, schematic, jobset, template info."""

from __future__ import annotations

import html
import json
import uuid
from pathlib import Path

from .data import FINISHES, Data, Options, Rules, Stackup, rules_for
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


def title(d: Data, s: Stackup) -> str:
    """The template's name in KiCad's New Project from Template dialog (sorted by it)."""
    extra = ", no requirement" if s.id.endswith("-NOREQ") else (", default" if s.default else "")
    return f"{d.name} {s.id} - {s.layers} layers, {s.thickness:g} mm, {s.copper_label()}{extra}"


def template_folder(d: Data, s: Stackup, o: Options) -> str:
    name = f"{d.cfg.get('template_prefix', d.fab)}-{s.id}"
    default = Options()
    if o.profile != default.profile:
        name += f"-{o.profile}"
    if o.finish != default.finish:
        name += f"-{o.finish}"
    if o.mask != default.mask:
        name += f"-{o.mask}"
    return name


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


def board_text(d: Data, s: Stackup, o: Options) -> str:
    caps_file = f"fabs/{d.fab}/capabilities.toml"
    lines = ["(kicad_pcb", f"\t(version {PCB_VERSION})", '\t(generator "fabstack")', '\t(generator_version "10.0")',
             "\t(general", f"\t\t(thickness {_n(board_thickness(d, s))})", "\t\t(legacy_teardrops no)", "\t)",
             '\t(paper "A4")',
             "\t(title_block",
             f"\t\t(company {_q(o.company)})",
             f"\t\t(comment 1 {_q(describe(d, s, o))})",
             f"\t\t(comment 2 {_q(f'Rules from {caps_file}, checked ' + d.caps['verified_on'])})",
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


def netclass(c: dict) -> dict:
    return dict(sorted({**NETCLASS_KEYS, **c}.items()))


def netclasses_for(rules: Rules) -> list[dict]:
    """House netclasses, widened where a heavy-copper board needs more than our defaults."""
    tw, cl = rules.board["min_track_width"], rules.board["min_clearance"]
    out = []
    for c in NETCLASSES:
        c = dict(c)
        for k in ("clearance", "diff_pair_gap"):
            c[k] = max(c[k], cl)
        for k in ("track_width", "diff_pair_width"):
            c[k] = max(c[k], tw)
        out.append(netclass(c))
    return out


def text_variables(d: Data, s: Stackup) -> dict:
    return {"FAB": d.name, "FAB_STACKUP": s.id}


def project_dict(d: Data, s: Stackup, o: Options, name: str, rules: Rules) -> dict:
    return {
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
        "pcbnew": {"page_layout_descr_file": ""},
        "sheets": [],
        "text_variables": text_variables(d, s),
    }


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

def schematic_text(d: Data, s: Stackup, o: Options) -> str:
    return "\n".join([
        "(kicad_sch", f"\t(version {SCH_VERSION})", '\t(generator "eeschema")', '\t(generator_version "9.0")',
        f'\t(uuid "{uuid.uuid5(uuid.NAMESPACE_URL, f"fabstack:{d.fab}:{s.id}")}")',   # stable: regenerating changes nothing
        '\t(paper "A4")',
        "\t(title_block", f"\t\t(company {_q(o.company)})", f"\t\t(comment 1 {_q(describe(d, s, o))})", "\t)",
        "\t(lib_symbols)", "\t(sheet_instances", '\t\t(path "/"', '\t\t\t(page "1")', "\t\t)", "\t)",
        "\t(embedded_fonts no)", ")", ""])


def order_note(d: Data, s: Stackup) -> str:
    if s.derived:
        return f"<p><b>Derived stackup:</b> {html.escape(s.note)}.</p>"
    if s.id.endswith("-NOREQ"):
        return (f"<p>{d.name}'s stackup when you ask for none: order with <b>Impedance control &rarr; No</b> "
                "(or \"No requirement\").</p>")
    note = f"<p>Order the board with stackup <b>{html.escape(s.id)}</b> (Impedance control &rarr; specified stackup)"
    return note + (", or with no requirement: this is also the default.</p>" if s.default else ".</p>")


def info_html(d: Data, s: Stackup, o: Options, rules: Rules) -> str:
    rows = []
    for k, name in enumerate(_copper_names(s.layers)):
        rows.append(f"<tr><td>{name}</td><td>copper</td><td>{_n(s.copper[k])}</td></tr>")
        if k < len(s.dielectrics):
            diel = s.dielectrics[k]
            mats = " + ".join(m for m, _ in diel.plies)
            rows.append(f"<tr><td></td><td>{diel.type} ({mats})</td><td>{_n(diel.thickness)}</td></tr>")
    rule_rows = "".join(f"<tr><td>{html.escape(a)}</td><td>{html.escape(b)}</td></tr>" for a, b in rules.summary)
    laminate = d.material_set(s.layers)
    src = d.sources.get(s.source, {})
    when = src.get("fetched_on") or src.get("verified_on") or ""
    summary = (f"{s.layers} layers, {s.thickness:g} mm, {s.copper_label()} copper, {laminate}. "
               f"{o.finish}, {o.profile} design rules from {d.name}'s capabilities, and a jobset for the order files.")
    return f"""<html>
  <head>
    <title>{html.escape(title(d, s))}</title>
    <meta name="description" content="{html.escape(summary)}">
  </head>
  <body>
    <h1>{html.escape(d.name)} {html.escape(s.id)}</h1>
    <h2>{s.layers} layers, {s.thickness:g} mm, {html.escape(s.copper_label())} copper, {o.finish}, {o.profile} design rules</h2>
    {order_note(d, s)}
    <table border="1" cellpadding="3">
      <tr><th>Layer</th><th>Type</th><th>mm</th></tr>
      {''.join(rows)}
    </table>
    <p>Laminate {html.escape(laminate)}; finished thickness {board_thickness(d, s):g} mm with solder mask.</p>
    <h3>Design rules</h3>
    <table border="1" cellpadding="3">{rule_rows}</table>
    <p>Order files: open <b>{html.escape(jobset_file_name(d))}</b> in the project and click Generate.</p>
    <p>From <a href="{d.caps['source']}">{html.escape(d.name)}'s capabilities</a> (checked {d.caps['verified_on']})
       and <a href="{d.stack_cfg['source']}">stackups</a>{f' ({html.escape(when)})' if when else ''}.
       Generated by tools/fabstack in the FabLabs KiCad library.</p>
  </body>
</html>
"""


# --------------------------------------------------------------------------- template folder

def template_files(d: Data, s: Stackup, o: Options, name: str | None = None) -> dict[str, str]:
    name = name or s.id
    rules = rules_for(d, s, o)
    return {
        f"{name}.kicad_pcb": board_text(d, s, o),
        f"{name}.kicad_pro": json.dumps(project_dict(d, s, o, name, rules), indent=2) + "\n",
        f"{name}.kicad_dru": dru_text(d, s, o, rules),
        f"{name}.kicad_sch": schematic_text(d, s, o),
        jobset_file_name(d): jobset_text(d, s),
        "meta/info.html": info_html(d, s, o, rules),
    }


def write_template(d: Data, s: Stackup, o: Options, out_dir: Path, folder_name: str | None = None,
                   name: str | None = None) -> Path:
    folder = out_dir / (folder_name or template_folder(d, s, o))
    (folder / "meta").mkdir(parents=True, exist_ok=True)
    for rel, text in template_files(d, s, o, name).items():
        (folder / rel).write_text(text, encoding="utf-8", newline="\n")
    return folder
