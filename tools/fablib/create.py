"""new-passive: create a fully populated derived passive (R, C, L, FB, LED) from JLCPCB data.

The new symbol is a copy of an existing sibling (same base symbol, preferably the
same package), so field positions and styling match the rest of the library.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import sexpr
from .fixes import fix_field_order, fix_missing_fields, set_field
from .jlc import JLC, JLCError, Part, base_for, build_description, dielectric, parse_si, passive_name
from .model import Symbol
from .rules import Library

PREFIX = {"!R": "R", "!C": "C", "!L": "L", "!FB": "FB", "!LED": "LED", "!C_polarised": "C"}
NEW_PART_VERSION = "0.1.0"        # 0.x.y = not reviewed yet


@dataclass
class Plan:
    part: Part
    base: str
    name: str
    value: str
    footprint: str
    description: str
    sibling: Symbol | None
    candidates: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- searching

def _rank(row: dict) -> tuple:
    return (not row.get("is_basic"), not row.get("is_preferred"), row.get("price1") or row.get("price") or 1e9)


def find_resistors(client: JLC, package: str, value: str, tolerance: float) -> list[dict]:
    ohms = parse_si(value)
    if ohms is None:
        raise JLCError(f"can't read resistance {value!r} (use e.g. 4k7, 4.7k, 49R9, 100R)")
    for basic_only in (True, False):
        rows = [r for r in client.resistors(package, ohms, basic_only)
                if abs((r.get("resistance") or -1) - ohms) <= ohms * 1e-6
                and abs((r.get("tolerance_fraction") or 0) * 100 - tolerance) < 1e-6
                and not r.get("is_multi_resistor_chip") and not r.get("is_potentiometer")]
        if rows:
            return sorted(rows, key=_rank)
    return []


def find_capacitors(client: JLC, package: str, value: str, min_volts: float, diel: str | None) -> list[dict]:
    farads = parse_si(value)
    if farads is None:
        raise JLCError(f"can't read capacitance {value!r} (use e.g. 100n, 2u2, 4.7u, 15p)")
    want = dielectric(diel) if diel else None
    for basic_only in (True, False):
        rows = [r for r in client.capacitors(package, farads, basic_only)
                if abs((r.get("capacitance_farads") or -1) - farads) <= farads * 1e-6
                and (r.get("voltage_rating") or 0) >= min_volts
                and (want is None or dielectric(r.get("temperature_coefficient") or "") == want)
                and not r.get("is_polarized")]
        if rows:
            return sorted(rows, key=lambda r: (_rank(r)[:2], r.get("voltage_rating") or 0, _rank(r)[2]))
    return []


# --------------------------------------------------------------------------- planning

def _token(name: str) -> str:
    parts = name.split("_")
    return parts[1] if len(parts) > 1 else ""


def pick_sibling(lib: Library, base: str, name: str) -> Symbol | None:
    sibs = [s for s in lib.symbols.values() if s.extends == base]
    if not sibs:
        return None
    tok = _token(name)
    filled = lambda s: sum(1 for f in s.fields if f.value.strip())  # noqa: E731
    return max(sibs, key=lambda s: (_token(s.name) == tok, filled(s)))


def pick_footprint(lib: Library, base: str, name: str) -> str | None:
    tok = _token(name)
    used = Counter(s.field("Footprint") for s in lib.symbols.values()
                   if s.extends == base and _token(s.name) == tok and (s.field("Footprint") or "").startswith(lib.name + ":"))
    if used:
        return used.most_common(1)[0][0]
    prefix = PREFIX.get(base)
    if prefix and re.fullmatch(r"\d{4,5}", tok):
        for fp in sorted(lib.footprints):
            if re.fullmatch(rf"{prefix}_{tok}_\d{{4,5}}M", fp):
                return f"{lib.name}:{fp}"
    return None


def plan(lib: Library, part: Part, *, name: str | None = None, footprint: str | None = None,
         candidates: list[dict] | None = None) -> Plan:
    base = base_for(part)
    if base is None or base not in lib.symbols:
        raise JLCError(f"{part.code} ({part.category}) is not a passive this tool knows how to make "
                       "(resistor, ceramic/electrolytic/tantalum capacitor, inductor, ferrite bead, LED)")
    auto_name, value = passive_name(part, base)
    name = name or auto_name
    if not name:
        raise JLCError(f"can't work out a name for {part.code} from its data - pass --name")
    pat = lib.cfg["names"]["derived"].get(base)
    notes = []
    if pat and not re.match(pat, name):
        notes.append(f"name {name!r} does not match the {base} naming pattern - check it")
    sib = pick_sibling(lib, base, name)
    fp = footprint or pick_footprint(lib, base, name)
    if fp and ":" not in fp:
        fp = f"{lib.name}:{fp}"
    if not fp:
        raise JLCError(f"no footprint for {name} in this library - pass --footprint <name>")
    if fp.split(":", 1)[1] not in lib.footprints:
        raise JLCError(f"footprint {fp} does not exist in this library")
    template = lib.symbols[base].field("Description") or ""
    desc, missing = build_description(template, part) if "{" in template else (part.description, [])
    if missing:
        notes.append("description: no data for " + ", ".join("{" + m + "}" for m in missing))
    if not part.in_jlc:
        notes.append(f"{part.code} is not in the JLCPCB parts library")
    elif part.pcba_type == "Extended":
        notes.append("Extended part: JLCPCB charges a feeder-loading fee per unique Extended part")
    return Plan(part, base, name, value or name.split("_")[2], fp, desc, sib, candidates or [], notes)


def existing_with_code(lib: Library, code: str) -> list[str]:
    return [s.name for s in lib.symbols.values() if (s.field("JLCPCB Part #") or "").strip() == code]


# --------------------------------------------------------------------------- writing

def build_symbol(lib: Library, p: Plan) -> Symbol:
    path = lib.sym_dir / f"{p.name}.kicad_sym"
    if p.sibling is not None:
        doc = sexpr.load(p.sibling.path)
        node = next(doc.root.lists("symbol"))
        for extra in list(node.lists("symbol")):   # derived symbols draw nothing themselves
            node.remove(extra)
    else:
        nl = "\n"
        doc = sexpr.parse(f'(kicad_symbol_lib{nl}\t(version {lib.cfg["kicad"]["symbol_version"]}){nl}'
                          f'\t(generator "kicad_symbol_editor"){nl}\t(generator_version "{lib.cfg["kicad"]["generator_version"]}")'
                          f'{nl}\t(symbol "x"{nl}\t\t(extends "{p.base}"){nl}\t\t(embedded_fonts no){nl}\t){nl}){nl}')
        node = next(doc.root.lists("symbol"))
    sym = Symbol(path, doc, doc.root, node, 1)
    node.set_value(0, p.name, string=True)
    node.first("extends").set_value(0, p.base, string=True)
    ref = (lib.symbols[p.base].field("Reference") or "").strip()
    values = {
        "Reference": ref,
        "Value": p.value,
        "Footprint": p.footprint,
        "Datasheet": p.part.datasheet,
        "Description": p.description,
        "Part Version": NEW_PART_VERSION,
        "Manufacturer": lib.canonical_manufacturer(p.part.manufacturer) or p.part.manufacturer,
        "MFR.Part #": p.part.mpn,
        "JLCPCB Part #": p.part.code,
        "JLCPCB Category": p.part.category,
        "JLCPCB PCBA Type": p.part.pcba_type or "Not stocked",
    }
    for k, v in values.items():
        set_field(lib, sym, k, v)
    if p.sibling is None:
        for k in ("ki_keywords", "ki_fp_filters"):
            v = lib.symbols[p.base].field(k)
            if v:
                set_field(lib, sym, k, v)
    fix_missing_fields(lib, sym)
    fix_field_order(lib, sym)
    return sym


def render(sym: Symbol) -> str:
    return sym.doc.dumps()


def write(sym: Symbol) -> Path:
    if sym.path.exists():
        raise JLCError(f"{sym.path.name} already exists")
    sym.save()
    return sym.path
