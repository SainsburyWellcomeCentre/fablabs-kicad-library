"""Library model + every audit rule.

A rule is a function decorated with :func:`rule`. It receives the loaded
:class:`Library` and yields ``(item, message, path)`` tuples. The values it
checks against come from ``tools/library_rules.toml``.
"""

from __future__ import annotations

import re
import tomllib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

from . import model
from .model import Block, Footprint, Symbol

SEVERITIES = ("error", "warn", "info")

TOOLS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = TOOLS_DIR.parent
DEFAULT_CONFIG = TOOLS_DIR / "library_rules.toml"


# --------------------------------------------------------------------------- library

class Library:
    """Everything in the repository, loaded once."""

    def __init__(self, root: Path = REPO_ROOT, config_path: Path = DEFAULT_CONFIG):
        self.root = Path(root)
        with open(config_path, "rb") as f:
            self.cfg = tomllib.load(f)
        lib = self.cfg["library"]
        self.name = lib["name"]
        self.sym_dir = self.root / lib["symbol_dir"]
        self.fp_dir = self.root / lib["footprint_dir"]
        self.model_dir = self.root / lib["model_dir"]
        self.block_dir = self.root / lib["block_dir"]
        self.load_errors: list[tuple[Path, str]] = []

        self.symbols: dict[str, Symbol] = {}
        for p in sorted(self.sym_dir.glob("*.kicad_sym")):
            try:
                s = model.load_symbol(p)
                self.symbols[s.file_stem] = s
            except Exception as e:  # noqa: BLE001 - report, don't crash
                self.load_errors.append((p, str(e)))

        self.footprints: dict[str, Footprint] = {}
        for p in sorted(self.fp_dir.glob("*.kicad_mod")):
            try:
                fp = model.load_footprint(p)
                self.footprints[fp.file_stem] = fp
            except Exception as e:  # noqa: BLE001
                self.load_errors.append((p, str(e)))

        self.blocks: list[Block] = []
        if self.block_dir.exists():
            for p in sorted(self.block_dir.glob("*.kicad_block")):
                try:
                    self.blocks.append(model.load_block(p))
                except Exception as e:  # noqa: BLE001
                    self.load_errors.append((p, str(e)))

        self.model_files: dict[str, Path] = {}
        if self.model_dir.exists():
            self.model_files = {p.name: p for p in sorted(self.model_dir.iterdir()) if p.is_file()}

    # -- helpers --------------------------------------------------------------
    def rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def canonical_manufacturer(self, name: str) -> str | None:
        """The standard spelling of a manufacturer ([manufacturers] in the rules), or None if unknown."""
        if not hasattr(self, "_makers"):
            self._makers = {}
            for canon, aliases in self.cfg.get("manufacturers", {}).items():
                for n in (canon, *aliases):
                    self._makers[re.sub(r"[^a-z0-9]", "", n.lower())] = canon
        return self._makers.get(re.sub(r"[^a-z0-9]", "", (name or "").lower()))

    def is_orderable(self, s: Symbol) -> bool:
        return not (s.is_base or s.is_power or s.name in self.cfg["symbol"]["style"]["power_symbols"])

    def split_lib_id(self, lib_id: str) -> tuple[str, str]:
        lib, _, name = lib_id.partition(":")
        return (lib, name) if name else ("", lib)

    def footprint_users(self) -> Counter:
        used: Counter = Counter()
        for s in self.symbols.values():
            fp = s.field("Footprint") or ""
            lib, name = self.split_lib_id(fp)
            if lib == self.name:
                used[name] += 1
        for b in self.blocks:
            for fp in b.footprints:
                lib, name = self.split_lib_id(fp)
                if lib == self.name:
                    used[name] += 1
        return used

    def model_file_for(self, model_path: str) -> str | None:
        """File name in the model dir that a model path points at, or None if outside it."""
        prefix = self.cfg["models"]["prefix"]
        if model_path.startswith(prefix):
            return model_path[len(prefix):]
        return None


# --------------------------------------------------------------------------- rule registry

@dataclass(frozen=True)
class Issue:
    rule: str
    severity: str
    kind: str
    item: str
    message: str
    fixable: bool
    path: str


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str
    kind: str
    title: str
    fixable: bool
    func: Callable[[Library], Iterable[tuple]]


RULES: dict[str, Rule] = {}


def rule(id: str, severity: str, kind: str, title: str, fixable: bool = False):
    assert severity in SEVERITIES
    def deco(func):
        RULES[id] = Rule(id, severity, kind, title, fixable, func)
        return func
    return deco


def run(lib: Library, rule_ids: Iterable[str] | None = None) -> list[Issue]:
    issues: list[Issue] = []
    selected = [r for r in RULES.values() if rule_ids is None or r.id in rule_ids]
    for p, err in lib.load_errors:
        issues.append(Issue("parse-error", "error", "file", p.name, err, False, lib.rel(p)))
    for r in selected:
        for item, message, path in r.func(lib):
            issues.append(Issue(r.id, r.severity, r.kind, item, message, r.fixable, path))
    return issues


# --------------------------------------------------------------------------- shared helpers

def on_grid(v: float, grid: float) -> bool:
    return abs(round(v / grid) * grid - v) < 1e-4


def fmt(v: float | None) -> str:
    if v is None:
        return "default"
    return f"{v:g}"


def normalize_category(cat: str) -> str:
    """'Resistors/Chip Resistor ' -> 'Resistors / Chip Resistor'. Slashes inside brackets are kept."""
    parts, buf, depth = [], [], 0
    for ch in cat:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(depth - 1, 0)
        if ch == "/" and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    parts = [re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", re.sub(r"\s+", " ", p))).strip() for p in parts]
    return " / ".join(p for p in parts if p)


def sanitize_name(mpn: str) -> str:
    s = re.sub(r"[ ,()/]+", "_", mpn.strip())
    return re.sub(r"_+", "_", s).strip("_")


def _syms(lib: Library) -> Iterator[Symbol]:
    return iter(lib.symbols.values())


def _p(lib: Library, obj) -> str:
    return lib.rel(obj.path)


# =========================================================================== SYMBOL RULES

@rule("sym-format-version", "warn", "symbol", "Not saved in the KiCad 10 format", fixable=True)
def _(lib):
    k = lib.cfg["kicad"]
    for s in _syms(lib):
        if s.version != str(k["symbol_version"]) or s.generator_version != k["generator_version"]:
            yield s.name, f"version {s.version}, generator {s.generator_version}", _p(lib, s)


@rule("sym-file-name", "error", "symbol", "File name must equal the symbol name (one symbol per file)")
def _(lib):
    for s in _syms(lib):
        if s.name != s.file_stem:
            yield s.file_stem, f"file holds symbol '{s.name}'", _p(lib, s)
        if s.symbol_count != 1:
            yield s.file_stem, f"{s.symbol_count} symbols in one file", _p(lib, s)


@rule("sym-name-chars", "warn", "symbol", "Name contains spaces, commas, brackets or slashes")
def _(lib):
    pat = re.compile(lib.cfg["names"]["allowed"])
    for s in _syms(lib):
        if not pat.match(s.name):
            yield s.name, f"suggest '{sanitize_name(s.name)}'", _p(lib, s)


@rule("sym-field-unknown", "warn", "symbol", "Field not in the standard schema", fixable=True)
def _(lib):
    f = lib.cfg["symbol"]["fields"]
    known = set(f["order"]) | set(f["extra_allowed"])
    for s in _syms(lib):
        for fld in s.fields:
            if fld.name in known:
                continue
            if fld.name in f["renames"]:
                yield s.name, f"'{fld.name}' -> rename to '{f['renames'][fld.name]}'", _p(lib, s)
            elif fld.name in f["remove"]:
                yield s.name, f"'{fld.name}' -> remove", _p(lib, s)
            else:
                yield s.name, f"'{fld.name}'", _p(lib, s)


def is_ki_field(name: str) -> bool:
    """ki_keywords / ki_fp_filters are only written by KiCad when non-empty: absent == empty."""
    return name.startswith("ki_")


@rule("sym-field-missing", "error", "symbol", "Standard field is missing", fixable=True)
def _(lib):
    f = lib.cfg["symbol"]["fields"]
    want = [x for x in f["order"] if x not in f["optional"] and not is_ki_field(x)]
    for s in _syms(lib):
        if s.is_power or s.name in lib.cfg["symbol"]["style"]["power_symbols"]:
            continue
        have = {fld.name for fld in s.fields} | {f["renames"].get(fld.name) for fld in s.fields}
        missing = [x for x in want if x not in have]
        if missing:
            yield s.name, ", ".join(missing), _p(lib, s)


@rule("sym-field-order", "warn", "symbol", "Fields not in the standard order", fixable=True)
def _(lib):
    order = lib.cfg["symbol"]["fields"]["order"]
    for s in _syms(lib):
        present = [fld.name for fld in s.fields if fld.name in order]
        expected = [x for x in order if x in present]
        if present != expected:
            yield s.name, "", _p(lib, s)


@rule("sym-field-empty", "error", "symbol", "Required field is empty")
def _(lib):
    f = lib.cfg["symbol"]["fields"]
    for s in _syms(lib):
        if s.is_power or s.name in lib.cfg["symbol"]["style"]["power_symbols"]:
            continue
        req = f["required_base"] if s.is_base else f["required"]
        empty = [x for x in req
                 if (s.field(x) is not None and not s.field(x).strip()) or (s.field(x) is None and is_ki_field(x))]
        # a part that is not stocked at JLC has no JLC number
        if s.field("JLCPCB PCBA Type") == "Not stocked" and "JLCPCB Part #" in empty:
            empty.remove("JLCPCB Part #")
        if empty:
            yield s.name, ", ".join(empty), _p(lib, s)


@rule("sym-field-whitespace", "warn", "symbol", "Field value has leading/trailing spaces", fixable=True)
def _(lib):
    for s in _syms(lib):
        for fld in s.fields:
            if fld.value != fld.value.strip():
                yield s.name, f"{fld.name} = {fld.value!r}", _p(lib, s)


@rule("sym-description-template", "error", "symbol", "Description still contains {template} braces")
def _(lib):
    for s in _syms(lib):
        d = s.field("Description") or ""
        if lib.is_orderable(s) and ("{" in d or "}" in d):
            yield s.name, d, _p(lib, s)


@rule("sym-jlc-part", "error", "symbol", "JLCPCB Part # is not C<digits>")
def _(lib):
    pat = re.compile(lib.cfg["symbol"]["values"]["jlc_part"])
    for s in _syms(lib):
        v = (s.field("JLCPCB Part #") or "").strip()
        if v and not pat.match(v):
            yield s.name, repr(v), _p(lib, s)


@rule("sym-pcba-type", "error", "symbol", "JLCPCB PCBA Type is not Basic/Preferred/Extended/Not stocked", fixable=True)
def _(lib):
    allowed = lib.cfg["symbol"]["values"]["pcba_types"]
    for s in _syms(lib):
        v = s.field("JLCPCB PCBA Type")
        if v and v not in allowed:
            yield s.name, repr(v), _p(lib, s)


@rule("sym-part-version", "warn", "symbol", "Part Version is not MAJOR.MINOR.PATCH")
def _(lib):
    pat = re.compile(lib.cfg["symbol"]["values"]["part_version"])
    for s in _syms(lib):
        v = s.field("Part Version")
        if v and not pat.match(v):
            yield s.name, repr(v), _p(lib, s)


@rule("sym-datasheet-url", "warn", "symbol", "Datasheet is not an http(s) link")
def _(lib):
    pat = re.compile(lib.cfg["symbol"]["values"]["datasheet"])
    for s in _syms(lib):
        v = (s.field("Datasheet") or "").strip()
        if v and not pat.match(v):
            yield s.name, v, _p(lib, s)


@rule("sym-category-format", "warn", "symbol", "JLCPCB Category not written 'Top / Sub'", fixable=True)
def _(lib):
    for s in _syms(lib):
        v = s.field("JLCPCB Category") or ""
        if v and normalize_category(v) != v:
            yield s.name, f"{v!r} -> {normalize_category(v)!r}", _p(lib, s)


@rule("sym-designator", "error", "symbol", "Reference designator not in the allowed list", fixable=True)
def _(lib):
    d = lib.cfg["symbol"]["designators"]
    for s in _syms(lib):
        ref = s.field("Reference") or ""
        if ref not in d["allowed"]:
            hint = f" -> {d['remap'][ref]}" if ref in d["remap"] else ""
            yield s.name, f"{ref!r}{hint}", _p(lib, s)


@rule("sym-designator-category", "warn", "symbol", "Designator does not match the JLCPCB Category")
def _(lib):
    table = lib.cfg["symbol"]["designators"]["by_category"]
    for s in _syms(lib):
        cat = normalize_category(s.field("JLCPCB Category") or "").lower()
        ref = s.field("Reference") or ""
        if not cat:
            continue
        for needle, want in table:
            if normalize_category(needle).lower() in cat:
                if ref != want:
                    yield s.name, f"{ref} -> {want} (category '{s.field('JLCPCB Category')}')", _p(lib, s)
                break


@rule("sym-derived-name", "warn", "symbol", "Derived part name does not follow its naming pattern")
def _(lib):
    pats = {k: re.compile(v) for k, v in lib.cfg["names"]["derived"].items()}
    for s in _syms(lib):
        if s.extends in pats and not pats[s.extends].match(s.name):
            yield s.name, f"from {s.extends}", _p(lib, s)


@rule("sym-passive-not-derived", "warn", "symbol", "Passive drawn standalone instead of derived from a base")
def _(lib):
    for s in _syms(lib):
        if s.extends or not lib.is_orderable(s):
            continue
        for prefix, base in (("R_", "!R"), ("C_AE_", "!C_polarised"), ("C_TAN_", "!C_polarised"),
                             ("C_", "!C"), ("L_", "!L"), ("FB_", "!FB"), ("LED_", "!LED")):
            if s.name.startswith(prefix):
                yield s.name, f"derive from {base}", _p(lib, s)
                break


@rule("sym-name-mpn", "warn", "symbol", "Symbol name does not match MFR.Part #")
def _(lib):
    prefixes = tuple(lib.cfg["names"]["descriptive_prefixes"])
    for s in _syms(lib):
        mpn = s.field("MFR.Part #") or ""
        if not lib.is_orderable(s) or s.name.startswith(prefixes) or not mpn.strip():
            continue
        if not sanitize_name(mpn).startswith(sanitize_name(s.name)):
            yield s.name, f"MFR.Part # = {mpn!r}", _p(lib, s)


def _mpn_key(x: str) -> str:
    """53261-0671, 532610671 and 0532610671 are one part number."""
    return re.sub(r"[^0-9A-Z]", "", x.upper()).lstrip("0")


@rule("sym-name-maker-format", "warn", "symbol", "Part not named in its manufacturer's part-number format")
def _(lib):
    """Some makers' numbers are written several ways (Molex: 53261-0671 / 532610671 / 0532610671); the library
    uses one ([names.manufacturer_format]) for the symbol, its MFR.Part # and a footprint named after the part."""
    formats = {k: re.compile(v) for k, v in lib.cfg["names"].get("manufacturer_format", {}).items()}
    for s in _syms(lib):
        fmt = formats.get(lib.canonical_manufacturer(s.field("Manufacturer") or "") or "")
        if fmt is None or not lib.is_orderable(s):
            continue
        mpn = s.field("MFR.Part #") or ""
        for what, value in (("name", s.name), ("MFR.Part #", mpn)):
            if value and not fmt.match(value):
                yield s.name, f"{what} {value!r} should match {fmt.pattern}", _p(lib, s)
        fp_lib, fp = lib.split_lib_id(s.field("Footprint") or "")
        if fp_lib == lib.name and mpn and fp != s.name and _mpn_key(fp) == _mpn_key(mpn):
            yield s.name, f"footprint {fp!r} should be named {s.name!r}", _p(lib, s)


@rule("sym-manufacturer-alias", "warn", "symbol", "Manufacturer not spelled the standard way", fixable=True)
def _(lib):
    for s in _syms(lib):
        m = (s.field("Manufacturer") or "").strip()
        canon = lib.canonical_manufacturer(m)
        if m and canon and canon != m:
            yield s.name, f"{m!r} -> {canon!r}", _p(lib, s)


@rule("sym-manufacturer-unknown", "info", "symbol", "Manufacturer not in [manufacturers] - add it to the rules")
def _(lib):
    for s in _syms(lib):
        m = (s.field("Manufacturer") or "").strip()
        if m and lib.canonical_manufacturer(m) is None:
            yield s.name, repr(m), _p(lib, s)


@rule("sym-footprint-external", "error", "symbol", "Footprint is not from this library")
def _(lib):
    for s in _syms(lib):
        fp = s.field("Footprint") or ""
        lib_name, _name = lib.split_lib_id(fp)
        if fp and lib_name != lib.name:
            yield s.name, fp if lib_name else f"{fp} (no library nickname)", _p(lib, s)


@rule("sym-footprint-missing", "error", "symbol", "Footprint does not exist in this library")
def _(lib):
    for s in _syms(lib):
        fp = s.field("Footprint") or ""
        lib_name, name = lib.split_lib_id(fp)
        if fp and lib_name == lib.name and name not in lib.footprints:
            yield s.name, fp, _p(lib, s)


# --- drawing style: only for symbols that own their graphics (not derived) ------------

def _drawn(lib: Library) -> Iterator[Symbol]:
    for s in _syms(lib):
        if not s.extends and not s.is_power and s.name not in lib.cfg["symbol"]["style"]["power_symbols"]:
            yield s


def _box_body(lib: Library, s: Symbol):
    if (s.field("Reference") or "") not in lib.cfg["symbol"]["style"]["box_designators"]:
        return None
    rects = [g for g in s.graphics if g.kind == "rectangle" and g.size]
    return max(rects, key=lambda g: g.size[0] * g.size[1]) if rects else None


@rule("sym-pin-grid", "error", "symbol", "Pin endpoint off the 1.27 mm grid")
def _(lib):
    grid = lib.cfg["symbol"]["style"]["grid"]
    for s in _drawn(lib):
        bad = [p.number or p.name for p in s.pins if not (on_grid(p.x, grid) and on_grid(p.y, grid))]
        if bad:
            yield s.name, f"pins {', '.join(bad[:8])}{' ...' if len(bad) > 8 else ''}", _p(lib, s)


@rule("sym-pin-type", "warn", "symbol", "Pin electrical type is 'unspecified'")
def _(lib):
    for s in _drawn(lib):
        bad = [p.number for p in s.pins if p.etype == "unspecified"]
        if bad:
            yield s.name, f"{len(bad)} pins: {', '.join(bad[:8])}{' ...' if len(bad) > 8 else ''}", _p(lib, s)


@rule("sym-text-size", "warn", "symbol", "Text not 1.27 mm")
def _(lib):
    want = lib.cfg["symbol"]["style"]["text_size"]
    for s in _drawn(lib):
        sizes = Counter(f"{h:g}x{w:g}" for h, w in s.text_sizes() if abs(h - want) > 1e-4 or abs(w - want) > 1e-4)
        if sizes:
            yield s.name, ", ".join(f"{k} x{n}" for k, n in sizes.most_common()), _p(lib, s)


@rule("sym-pin-name-offset", "warn", "symbol", "Pin-name offset not 0 / 0.508 / 1.016")
def _(lib):
    allowed = lib.cfg["symbol"]["style"]["pin_name_offsets"]
    for s in _drawn(lib):
        off = s.pin_name_offset
        if off is not None and not any(abs(off - a) < 1e-4 for a in allowed):
            yield s.name, fmt(off), _p(lib, s)


@rule("sym-box-body", "warn", "symbol", "Box-style body not 0.254 mm stroke / background fill", fixable=True)
def _(lib):
    st = lib.cfg["symbol"]["style"]
    for s in _drawn(lib):
        body = _box_body(lib, s)
        if body is None:
            continue
        probs = []
        if body.stroke is None or abs(body.stroke - st["body_stroke"]) > 1e-4:
            probs.append(f"stroke {fmt(body.stroke)}")
        if body.fill != "background":
            probs.append(f"fill {body.fill}")
        if probs:
            yield s.name, ", ".join(probs), _p(lib, s)


@rule("sym-box-pin-length", "warn", "symbol", "Box-style symbol pins not 2.54 mm")
def _(lib):
    want = lib.cfg["symbol"]["style"]["ic_pin_length"]
    for s in _drawn(lib):
        if _box_body(lib, s) is None:
            continue
        lengths = Counter(f"{p.length:g}" for p in s.pins if p.length > 0 and abs(p.length - want) > 1e-4)
        if lengths:
            yield s.name, ", ".join(f"{k} mm x{n}" for k, n in lengths.most_common()), _p(lib, s)


@rule("sym-graphic-stroke", "warn", "symbol", "Graphic stroke width not 0 / 0.1524 / 0.254")
def _(lib):
    allowed = lib.cfg["symbol"]["style"]["graphic_strokes"]
    for s in _drawn(lib):
        body = _box_body(lib, s)
        bad = Counter(fmt(g.stroke) for g in s.graphics
                      if g is not body and g.stroke is not None and not any(abs(g.stroke - a) < 1e-4 for a in allowed))
        if bad:
            yield s.name, ", ".join(f"{k} x{n}" for k, n in bad.most_common()), _p(lib, s)


# =========================================================================== FOOTPRINT RULES

def _fps(lib: Library) -> Iterator[Footprint]:
    return iter(lib.footprints.values())


@rule("fp-format-version", "warn", "footprint", "Not saved in the KiCad 10 format", fixable=True)
def _(lib):
    k = lib.cfg["kicad"]
    for fp in _fps(lib):
        if fp.version != str(k["footprint_version"]) or fp.generator_version != k["generator_version"]:
            yield fp.name, f"version {fp.version}, generator {fp.generator_version}", _p(lib, fp)


@rule("fp-file-name", "error", "footprint", "File name must equal the footprint name", fixable=True)
def _(lib):
    for fp in _fps(lib):
        if fp.name != fp.file_stem:
            yield fp.file_stem, f"file holds footprint '{fp.name}'", _p(lib, fp)


@rule("fp-name-chars", "warn", "footprint", "Name contains spaces, commas, brackets or slashes")
def _(lib):
    pat = re.compile(lib.cfg["names"]["allowed"])
    for fp in _fps(lib):
        if not pat.match(fp.name):
            yield fp.name, f"suggest '{sanitize_name(fp.name)}'", _p(lib, fp)


@rule("fp-no-pads", "error", "footprint", "Footprint has no pads")
def _(lib):
    for fp in _fps(lib):
        if not fp.pads:
            yield fp.name, "", _p(lib, fp)


@rule("fp-no-courtyard", "error", "footprint", "Footprint has no courtyard")
def _(lib):
    for fp in _fps(lib):
        if not any(g.layer.endswith("CrtYd") for g in fp.graphics):
            yield fp.name, "", _p(lib, fp)


@rule("fp-line-width", "warn", "footprint", "Silk 0.12 / Fab 0.10 / Courtyard 0.05 line widths", fixable=True)
def _(lib):
    st = lib.cfg["footprint"]["style"]
    want = {"SilkS": st["silk_width"], "Fab": st["fab_width"], "CrtYd": st["courtyard_width"]}
    for fp in _fps(lib):
        bad: Counter = Counter()
        for g in fp.graphics:
            suffix = g.layer.split(".")[-1]
            if suffix in want and g.width is not None and g.kind != "fp_poly" and abs(g.width - want[suffix]) > 1e-4:
                bad[f"{suffix} {fmt(g.width)}"] += 1
        if bad:
            yield fp.name, ", ".join(f"{k} x{n}" for k, n in bad.most_common()), _p(lib, fp)


def fab_text_wrong(st: dict, font: tuple | None) -> bool:
    """Visible Fab text must be exactly fab_text_size (h = w) and fab_text_thickness."""
    if not font:
        return False
    h, w, th = font
    return (abs(h - st["fab_text_size"]) > 1e-4 or abs(w - st["fab_text_size"]) > 1e-4
            or th is None or abs(th - st["fab_text_thickness"]) > 1e-4)


@rule("fp-text-size", "warn", "footprint",
      "Text size: visible Fab text not 0.1 mm / 0.015 mm, or other text under 0.25 mm", fixable=True)
def _(lib):
    st = lib.cfg["footprint"]["style"]
    for fp in _fps(lib):
        bad = []
        for t in fp.texts:
            label = t.name if t.kind == "property" else t.text
            if t.layer.endswith("Fab"):
                if not t.hidden and fab_text_wrong(st, t.font):
                    bad.append(f"{label} {t.font[0]:g}mm/{t.font[2] if t.font[2] is not None else 'default'}")
            elif t.font and t.font[0] < st["min_text_height"] - 1e-4:
                bad.append(f"{label} {t.font[0]:g}mm")
        if bad:
            yield fp.name, ", ".join(bad), _p(lib, fp)


@rule("fp-reference", "warn", "footprint", "REF** not on silkscreen at 1.0 mm / 0.15 mm", fixable=True)
def _(lib):
    st = lib.cfg["footprint"]["style"]
    for fp in _fps(lib):
        ref = next((t for t in fp.texts if (t.kind, t.name) in (("property", "Reference"), ("fp_text", "reference"))), None)
        if ref is None:
            yield fp.name, "no reference text", _p(lib, fp)
            continue
        probs = []
        if not ref.layer.endswith("SilkS"):
            probs.append(f"layer {ref.layer}")
        if ref.font:
            h, w, th = ref.font
            if abs(h - st["reference_size"]) > 1e-4 or abs(w - st["reference_size"]) > 1e-4:
                probs.append(f"size {h:g}x{w:g}")
            if th is not None and abs(th - st["reference_thickness"]) > 1e-4:
                probs.append(f"thickness {th:g}")
        if probs:
            yield fp.name, ", ".join(probs), _p(lib, fp)


@rule("fp-attr", "warn", "footprint", "Footprint type (SMD / through hole) not set")
def _(lib):
    allowed = lib.cfg["footprint"]["style"]["allowed_attrs"]
    for fp in _fps(lib):
        if not any(a in allowed for a in fp.attrs):
            yield fp.name, f"attr = {fp.attrs or 'none'}", _p(lib, fp)


@rule("fp-description", "warn", "footprint", "Footprint Description is empty")
def _(lib):
    for fp in _fps(lib):
        if not fp.description.strip():
            yield fp.name, "", _p(lib, fp)


@rule("fp-unused", "info", "footprint", "Footprint not used by any symbol or design block")
def _(lib):
    used = lib.footprint_users()
    for fp in _fps(lib):
        if fp.name not in used:
            yield fp.name, "", _p(lib, fp)


# =========================================================================== 3D MODEL RULES

@rule("model-none", "warn", "model", "Footprint has no 3D model")
def _(lib):
    for fp in _fps(lib):
        if not fp.models:
            yield fp.name, "", _p(lib, fp)


@rule("model-path", "error", "model", "3D model not referenced via ${FABLABS_KICAD_LIBRARY}/...3dshapes/", fixable=True)
def _(lib):
    allow_embedded = lib.cfg["models"]["allow_embedded"]
    for fp in _fps(lib):
        for m in fp.models:
            if m.startswith("kicad-embed://"):
                if not allow_embedded:
                    yield fp.name, f"embedded model {m}", _p(lib, fp)
            elif lib.model_file_for(m) is None:
                yield fp.name, m, _p(lib, fp)


@rule("model-file-missing", "error", "model", "3D model file does not exist")
def _(lib):
    for fp in _fps(lib):
        for m in fp.models:
            fname = lib.model_file_for(m)
            if fname is not None and fname not in lib.model_files:
                yield fp.name, m, _p(lib, fp)


@rule("model-extension", "warn", "model", "3D model is not a lower-case .step file", fixable=True)
def _(lib):
    ext = lib.cfg["models"]["extension"]
    for fp in _fps(lib):
        for m in fp.models:
            if not m.startswith("kicad-embed://") and not m.endswith(ext):
                yield fp.name, m.rsplit("/", 1)[-1], _p(lib, fp)


@rule("model-unused", "info", "model", "3D model file not used by any footprint")
def _(lib):
    used = set()
    for fp in _fps(lib):
        for m in fp.models:
            used.add(m.replace("\\", "/").rsplit("/", 1)[-1])
    for name, path in lib.model_files.items():
        if name not in used:
            yield name, "", lib.rel(path)


# =========================================================================== DESIGN BLOCK RULES

@rule("block-meta", "warn", "block", "Design block description/keywords empty")
def _(lib):
    for b in lib.blocks:
        empty = [k for k in ("description", "keywords") if not str(b.meta.get(k, "")).strip()]
        if empty:
            yield b.name, ", ".join(empty) + " empty", lib.rel(b.path)


@rule("block-symbol-link", "error", "block", "Design block uses a symbol that is missing or from another library")
def _(lib):
    for b in lib.blocks:
        for lid in sorted(set(b.lib_ids)):
            lib_name, name = lib.split_lib_id(lid)
            if lib_name != lib.name:
                yield b.name, f"external symbol {lid}", lib.rel(b.path)
            elif name not in lib.symbols:
                yield b.name, f"missing symbol {lid}", lib.rel(b.path)


@rule("block-footprint-link", "error", "block", "Design block uses a footprint that is missing or from another library")
def _(lib):
    for b in lib.blocks:
        for fid in sorted(set(b.footprints)):
            lib_name, name = lib.split_lib_id(fid)
            if lib_name != lib.name:
                yield b.name, f"external footprint {fid}", lib.rel(b.path)
            elif name not in lib.footprints:
                yield b.name, f"missing footprint {fid}", lib.rel(b.path)


@rule("block-fp-line-width", "warn", "block", "Footprints in the design block's PCB don't use the standard line widths",
      fixable=True)
def _(lib):
    from .sexpr import load

    st = lib.cfg["footprint"]["style"]
    want = {"SilkS": st["silk_width"], "Fab": st["fab_width"], "CrtYd": st["courtyard_width"]}
    for b in lib.blocks:
        path = b.path / f"{b.name}.kicad_pcb"
        if not path.exists():
            continue
        bad = 0
        for fp in load(path).root.lists("footprint"):
            for n in fp.lists():
                if n.head in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_curve"):
                    suffix = (n.get("layer") or "").split(".")[-1]
                    st_node = n.first("stroke")
                    w = st_node.get("width") if st_node is not None else n.get("width")
                    if suffix in want and w is not None and abs(float(w) - want[suffix]) > 1e-4:
                        bad += 1
        if bad:
            yield b.name, f"{bad} lines", lib.rel(path)


@rule("block-stray-files", "info", "block", "KiCad history/backup files inside a design block", fixable=True)
def _(lib):
    for b in lib.blocks:
        for p in b.stray:
            yield b.name, p.name, lib.rel(p)
