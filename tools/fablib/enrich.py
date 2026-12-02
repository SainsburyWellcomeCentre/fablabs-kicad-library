"""jlc-enrich: fill in and cross-check symbol part data from JLCPCB/LCSC.

Empty fields are filled in. Fields that already have a value are only compared:
a difference is reported, and replaced only when that field is listed in
``overwrite``. The MPN is never changed silently, because a mismatch means the
JLCPCB number or the MPN is wrong and a person has to decide which.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .fixes import set_field
from .jlc import JLC, JLCError, Part, base_for, build_description, passive_name
from .model import Symbol
from .rules import Library

# --overwrite keys -> field names
OVERWRITE_KEYS = {
    "description": "Description",
    "pcba": "JLCPCB PCBA Type",
    "category": "JLCPCB Category",
    "manufacturer": "Manufacturer",
    "mpn": "MFR.Part #",
    "datasheet": "Datasheet",
    "value": "Value",
}
# Bases whose derived names are fully determined by the part data (a mismatch is an error).
STRICT_NAMES = ("!R", "!C")
PASSIVE_BASES = ("!R", "!C", "!C_polarised", "!L", "!FB", "!LED")


@dataclass
class Report:
    name: str
    code: str = ""
    mpn: str = ""
    changes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.changes or self.errors or self.warnings or self.notes)


def loose(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def same_mpn(a: str, b: str) -> bool:
    """JLC drops punctuation and leading zeros (Molex 0532610371 -> 532610371)."""
    return loose(a).lstrip("0") == loose(b).lstrip("0")


def _same_maker(a: str, b: str) -> bool:
    a, b = loose(a), loose(b)
    return a.startswith(b) or b.startswith(a)


# JLCPCB catch-all categories that say nothing about the part.
VAGUE_CATEGORIES = ("global sourcing parts", "others / others")


def _category_upgrade(old: str, new: str) -> bool:
    """True if JLC's category only adds detail or fixes formatting (safe to apply without asking)."""
    lo, ln = loose(old), loose(new)
    return lo == ln or ln.startswith(lo) or not re.search(r"[A-Za-z]{3}", old)


class _Editor:
    def __init__(self, lib: Library, s: Symbol, r: Report, overwrite: set[str]):
        self.lib, self.s, self.r, self.overwrite = lib, s, r, overwrite

    def set(self, fld: str, value: str, why: str = "") -> None:
        old = (self.s.field(fld) or "").strip()
        set_field(self.lib, self.s, fld, value)
        msg = f"{fld} = {value!r}" if not old else f"{fld} {old!r} -> {value!r}"
        self.r.changes.append(msg + (f"  ({why})" if why else ""))

    def consider(self, key: str, new: str, same, level: str = "warnings", upgrade=None,
                 why: str = "more specific / tidier") -> None:
        """Fill an empty field; replace a different value only if asked to (or ``upgrade`` says it's safe)."""
        fld = OVERWRITE_KEYS[key]
        new = (new or "").strip()
        if not new:
            return
        old = (self.s.field(fld) or "").strip()
        if not old:
            self.set(fld, new)
        elif not same(old, new):
            if key in self.overwrite:
                self.set(fld, new)
            elif upgrade is not None and upgrade(old, new):
                self.set(fld, new, why)
            else:
                getattr(self.r, level).append(f"{fld}: library {old!r}, JLC {new!r}  (--overwrite {key})")


def _find_code(client: JLC, s: Symbol, r: Report) -> str:
    mpn = (s.field("MFR.Part #") or "").strip()
    if not mpn:
        r.notes.append("no JLCPCB Part # and no MFR.Part # to look it up by")
        return ""
    rows = [x for x in client.search(mpn) if loose(x.get("mfr") or "") == loose(mpn)]
    rows.sort(key=lambda x: (not x.get("is_basic"), not x.get("is_preferred")))
    if len(rows) == 1:
        return f"C{rows[0]['lcsc']}"
    if rows:
        r.warnings.append("several JLCPCB parts have this MPN, set JLCPCB Part # by hand: "
                          + ", ".join(f"C{x['lcsc']}" for x in rows[:6]))
    else:
        r.notes.append(f"MPN {mpn!r} is not in the JLCPCB parts library")
    return ""


def enrich_symbol(lib: Library, s: Symbol, client: JLC, overwrite: set[str]) -> Report:
    r = Report(s.name)
    ed = _Editor(lib, s, r, overwrite)
    code = (s.field("JLCPCB Part #") or "").strip()
    if not code:
        if s.field("JLCPCB PCBA Type") == "Not stocked":
            return r
        code = _find_code(client, s, r)
        if not code:
            return r
        ed.set("JLCPCB Part #", code, "found by MPN")
    r.code = code

    part: Part | None = client.part(code)
    if part is None:
        r.errors.append(f"{code} is not known to JLCPCB or LCSC")
        return r
    r.mpn = part.mpn

    # -- availability -----------------------------------------------------------
    if not part.in_jlc:
        r.warnings.append(f"{code} is not in the JLCPCB parts library (only at LCSC)")
    if part.lifecycle and part.lifecycle.lower() not in ("normal", ""):
        r.warnings.append(f"lifecycle at LCSC: {part.lifecycle}")
    if part.stock == 0:
        r.notes.append("out of stock at LCSC")

    # -- identity -----------------------------------------------------------------
    lib_mpn = (s.field("MFR.Part #") or "").strip()
    if lib_mpn and part.mpn and not same_mpn(lib_mpn, part.mpn):
        if "mpn" in overwrite:
            ed.set("MFR.Part #", part.mpn)
        else:
            r.errors.append(f"MFR.Part # is {lib_mpn!r} but {code} is {part.mpn!r} - one of them is wrong "
                            "(--overwrite mpn to take JLC's)")
    elif not lib_mpn:
        ed.set("MFR.Part #", part.mpn)

    # -- plain data ---------------------------------------------------------------
    maker = lib.canonical_manufacturer(part.manufacturer) or part.manufacturer
    ed.consider("manufacturer", maker,
                lambda a, b: (lib.canonical_manufacturer(a) or a) == b or _same_maker(a, b), level="notes")
    ed.consider("datasheet", part.datasheet, lambda a, b: True)       # only fill when empty
    if not part.category.lower().startswith(VAGUE_CATEGORIES):
        ed.consider("category", part.category, lambda a, b: a == b, upgrade=_category_upgrade)
    if part.in_jlc:
        # Basic/Preferred/Extended is JLCPCB's own classification and changes over time: always sync it.
        ed.consider("pcba", part.pcba_type, lambda a, b: a == b, upgrade=lambda a, b: True,
                    why="JLCPCB reclassified it")
    elif (s.field("JLCPCB PCBA Type") or "") in ("Basic", "Preferred"):
        r.warnings.append("JLCPCB PCBA Type says it is stocked, but JLCPCB does not list it")

    # -- description from the base template ----------------------------------------
    base = lib.symbols.get(s.extends or "")
    template = base.field("Description") if base is not None else ""
    if template and "{" in template:
        gen, missing = build_description(template, part)
        old = (s.field("Description") or "").strip()
        if missing and not gen:
            r.notes.append(f"{s.extends} template uses placeholders fablib can't fill ("
                           + ", ".join("{" + m + "}" for m in missing) + ") - write the Description by hand")
        elif missing:
            r.notes.append("description template: no data for " + ", ".join("{" + m + "}" for m in missing))
        if gen and gen != old:
            if not old or "{" in old or "}" in old or "description" in overwrite:
                ed.set("Description", gen, f"from {s.extends}")
            else:
                r.notes.append(f"Description would be {gen!r}  (--overwrite description)")
    elif not (s.field("Description") or "").strip() and part.description:
        ed.set("Description", part.description, "supplier description - check it")

    # -- does the name describe this part? -----------------------------------------
    if s.extends in PASSIVE_BASES:
        cat_base = base_for(part)
        if cat_base and cat_base != s.extends:
            r.warnings.append(f"derived from {s.extends}, but JLC category '{part.category}' suggests {cat_base}")
        exp_name, exp_val = passive_name(part, s.extends)
        if exp_name and exp_name != s.name:
            msg = f"name implies a different part: {code} is {exp_name}"
            (r.errors if s.extends in STRICT_NAMES else r.notes).append(msg)
        if exp_val and s.extends in STRICT_NAMES:
            ed.consider("value", exp_val, lambda a, b: a == b)
    return r


def enrich(lib: Library, client: JLC, only=None, overwrite: set[str] | None = None, write: bool = False,
           progress=None) -> list[Report]:
    overwrite = overwrite or set()
    reports = []
    targets = [s for s in lib.symbols.values() if lib.is_orderable(s) and (only is None or only(s.name))]
    for n, s in enumerate(targets, 1):
        if progress:
            progress(n, len(targets), s.name)
        try:
            r = enrich_symbol(lib, s, client, overwrite)
        except JLCError as e:
            r = Report(s.name, errors=[f"lookup failed: {e}"])
        if r.changes and write:
            s.save()
        reports.append(r)
    return reports
