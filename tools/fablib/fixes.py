"""Automatic fixes for the mechanical rules.

Each fixer is idempotent: it normalises one aspect of a symbol/footprint and
returns a list of human-readable change descriptions (empty = nothing to do).
Fixers never invent part data - they only rename, reorder, reformat, or add
empty placeholders that a person (or jlc-enrich) fills in later.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .model import Footprint, Symbol, _f
from .rules import Library, _box_body, is_ki_field, normalize_category
from .sexpr import Q, SList, build, fmt_num


@dataclass(frozen=True)
class Fixer:
    rule: str
    kind: str          # "symbol" | "footprint" | "block"
    func: Callable


FIXERS: list[Fixer] = []


def fixer(rule: str, kind: str):
    def deco(func):
        FIXERS.append(Fixer(rule, kind, func))
        return func
    return deco


def _is_power(lib: Library, s: Symbol) -> bool:
    return s.is_power or s.name in lib.cfg["symbol"]["style"]["power_symbols"]


def _new_property(name: str, value: str) -> SList:
    return build(["property", Q(name), Q(value), ["at", 0, 0, 0], ["show_name", "no"],
                  ["do_not_autoplace", "no"], ["hide", "yes"], ["effects", ["font", ["size", 1.27, 1.27]]]])


def set_field(lib: Library, s: Symbol, name: str, value: str) -> None:
    """Set a symbol field, adding it (hidden, in the standard position) if it is missing."""
    node = s.field_node(name)
    if node is not None:
        node.set_value(1, value, string=True)
        return
    props = list(s.node.lists("property"))
    idx = next(i for i, it in enumerate(s.node.items) if it is props[-1]) + 1 if props else len(s.node.items)
    s.node.insert(idx, _new_property(name, value), depth=1)
    fix_field_order(lib, s)


# =========================================================================== symbols

@fixer("sym-field-unknown", "symbol")
def fix_field_names(lib: Library, s: Symbol) -> list[str]:
    f = lib.cfg["symbol"]["fields"]
    changes = []
    for old, new in f["renames"].items():
        old_node = s.field_node(old)
        if old_node is None:
            continue
        old_val = old_node.value(1, "")
        new_node = s.field_node(new)
        if new_node is None:
            old_node.set_value(0, new, string=True)
            changes.append(f"renamed field '{old}' -> '{new}'")
        elif not new_node.value(1, "").strip() or new_node.value(1, "").strip() == old_val.strip() or not old_val.strip():
            if old_val.strip() and not new_node.value(1, "").strip():
                new_node.set_value(1, old_val, string=True)
            s.node.remove(old_node)
            changes.append(f"merged field '{old}' into '{new}'")
        else:
            changes.append(f"CONFLICT: '{old}'={old_val!r} vs '{new}'={new_node.value(1)!r} - left for review")
    for name in f["remove"]:
        node = s.field_node(name)
        if node is not None:
            s.node.remove(node)
            changes.append(f"removed field '{name}'")
    return changes


@fixer("sym-field-whitespace", "symbol")
def fix_field_whitespace(lib: Library, s: Symbol) -> list[str]:
    changes = []
    for fld in s.fields:
        v = fld.value.strip()
        if v != fld.value:
            fld.node.set_value(1, v, string=True)
            changes.append(f"trimmed {fld.name}")
    return changes


@fixer("sym-pcba-type", "symbol")
def fix_pcba_type(lib: Library, s: Symbol) -> list[str]:
    node = s.field_node("JLCPCB PCBA Type")
    if node is None:
        return []
    v = node.value(1, "")
    for allowed in lib.cfg["symbol"]["values"]["pcba_types"]:
        if v != allowed and v.strip().lower() == allowed.lower():
            node.set_value(1, allowed, string=True)
            return [f"PCBA type {v!r} -> {allowed!r}"]
    return []


@fixer("sym-manufacturer-alias", "symbol")
def fix_manufacturer(lib: Library, s: Symbol) -> list[str]:
    node = s.field_node("Manufacturer")
    if node is None:
        return []
    v = node.value(1, "")
    canon = lib.canonical_manufacturer(v.strip())
    if v.strip() and canon and canon != v:
        node.set_value(1, canon, string=True)
        return [f"Manufacturer {v!r} -> {canon!r}"]
    return []


@fixer("sym-category-format", "symbol")
def fix_category(lib: Library, s: Symbol) -> list[str]:
    node = s.field_node("JLCPCB Category")
    if node is None:
        return []
    v = node.value(1, "")
    n = normalize_category(v)
    if v and n != v:
        node.set_value(1, n, string=True)
        return [f"category -> {n!r}"]
    return []


@fixer("sym-designator", "symbol")
def fix_designator(lib: Library, s: Symbol) -> list[str]:
    remap = lib.cfg["symbol"]["designators"]["remap"]
    node = s.field_node("Reference")
    if node is not None and node.value(1) in remap:
        old = node.value(1)
        node.set_value(1, remap[old], string=True)
        return [f"Reference {old} -> {remap[old]}"]
    return []


@fixer("sym-field-missing", "symbol")
def fix_missing_fields(lib: Library, s: Symbol) -> list[str]:
    if _is_power(lib, s):
        return []
    f = lib.cfg["symbol"]["fields"]
    props = list(s.node.lists("property"))
    if not props:
        return []
    changes = []
    for name in f["order"]:
        if name in f["optional"] or is_ki_field(name) or s.field_node(name) is not None:
            continue
        value = "0.0.0" if name == "Part Version" else ""
        last = list(s.node.lists("property"))[-1]
        idx = next(i for i, it in enumerate(s.node.items) if it is last) + 1
        s.node.insert(idx, _new_property(name, value), depth=1)
        changes.append(f"added empty field '{name}'" if not value else f"added field '{name}' = {value!r}")
    return changes


@fixer("sym-field-order", "symbol")
def fix_field_order(lib: Library, s: Symbol) -> list[str]:
    order = {n: i for i, n in enumerate(lib.cfg["symbol"]["fields"]["order"])}
    # Only the standard fields are sorted, within the slots they already occupy. Other fields
    # (ki_locked, ...) stay where they are: KiCad puts ki_locked before ki_keywords when it saves,
    # and moving it would make `fix` and `canonicalize` undo each other forever.
    slots = [i for i, it in enumerate(s.node.items)
             if isinstance(it, SList) and it.head == "property" and it.value(0) in order]
    props = [s.node.items[i] for i in slots]
    new = sorted(props, key=lambda p: order[p.value(0)])
    if [id(p) for p in new] == [id(p) for p in props]:
        return []
    # all properties share the same indentation, so swapping nodes keeps formatting
    pres = [p.pre for p in props]
    for slot, p, pre in zip(slots, new, pres):
        p.pre = pre
        s.node.items[slot] = p
    return ["reordered fields"]


@fixer("sym-box-body", "symbol")
def fix_box_body(lib: Library, s: Symbol) -> list[str]:
    if s.extends or _is_power(lib, s):
        return []
    body = _box_body(lib, s)
    if body is None:
        return []
    want = lib.cfg["symbol"]["style"]["body_stroke"]
    changes = []
    stroke = body.node.first("stroke")
    width = stroke.first("width") if stroke is not None else None
    if width is not None and abs(_f(width.value(0)) - want) > 1e-4:
        changes.append(f"body stroke {width.value(0)} -> {fmt_num(want)}")
        width.set_value(0, want)
    fill = body.node.first("fill")
    ftype = fill.first("type") if fill is not None else None
    if ftype is not None and ftype.value(0) != "background":
        changes.append(f"body fill {ftype.value(0)} -> background")
        ftype.set_value(0, "background")
    return changes


# =========================================================================== footprints

@fixer("fp-file-name", "footprint")
def fix_fp_name(lib: Library, fp: Footprint) -> list[str]:
    if fp.name != fp.file_stem:
        old = fp.name
        fp.node.set_value(0, fp.file_stem, string=True)
        return [f"footprint name {old!r} -> {fp.file_stem!r}"]
    return []


def _set_width(node: SList, w: float) -> bool:
    st = node.first("stroke")
    wn = st.first("width") if st is not None else node.first("width")
    if wn is None or abs(_f(wn.value(0)) - w) < 1e-4:
        return False
    wn.set_value(0, w)
    return True


def standard_widths(lib: Library) -> dict[str, float]:
    st = lib.cfg["footprint"]["style"]
    return {"SilkS": st["silk_width"], "Fab": st["fab_width"], "CrtYd": st["courtyard_width"]}


def normalise_widths(lib: Library, footprint: SList) -> dict[str, int]:
    """Set silk/fab/courtyard line widths in one footprint node. Returns {layer suffix: lines changed}."""
    want = standard_widths(lib)
    counts: dict[str, int] = {}
    for n in footprint.lists():
        if n.head in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_curve"):
            suffix = (n.get("layer") or "").split(".")[-1]
            if suffix in want and _set_width(n, want[suffix]):
                counts[suffix] = counts.get(suffix, 0) + 1
    return counts


@fixer("fp-line-width", "footprint")
def fix_fp_widths(lib: Library, fp: Footprint) -> list[str]:
    want = standard_widths(lib)
    return [f"{k} line width -> {fmt_num(want[k])} ({v} lines)" for k, v in normalise_widths(lib, fp.node).items()]


def _points(n: SList) -> list[tuple[float, float]]:
    pts = []
    for key in ("start", "end", "mid", "center"):
        c = n.first(key)
        if c is not None:
            pts.append((_f(c.value(0)), _f(c.value(1))))
    if n.head == "fp_circle" and n.first("center") is not None and n.first("end") is not None:
        cx, cy = _f(n.first("center").value(0)), _f(n.first("center").value(1))
        r = ((pts[-1][0] - cx) ** 2 + (pts[-1][1] - cy) ** 2) ** 0.5 if pts else 0
        pts += [(cx - r, cy - r), (cx + r, cy + r)]
    poly = n.first("pts")
    if poly is not None:
        pts += [(_f(xy.value(0)), _f(xy.value(1))) for xy in poly.lists("xy")]
    return pts


def body_size(fp: Footprint) -> tuple[float, float] | None:
    """Width/height of the Fab-layer outline (falls back to the courtyard)."""
    for suffix in ("Fab", "CrtYd"):
        pts = []
        for n in fp.node.lists():
            if n.head in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly") and (n.get("layer") or "").endswith(suffix):
                pts += _points(n)
        if pts:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            return max(xs) - min(xs), max(ys) - min(ys)
    return None


def fab_text_height(lib: Library, fp: Footprint) -> float:
    st = lib.cfg["footprint"]["style"]
    size = body_size(fp)
    if not size or min(size) <= 0:
        return st["fab_text_max"]
    w, h = size
    long_side, short_side = max(w, h), min(w, h)
    # fit ~3 characters along the long side, and no taller than 70 % of the short side
    ht = min(long_side / 2.5, short_side * 0.7)
    return round(min(max(ht, st["min_text_height"]), st["fab_text_max"]), 2)


def _set_font(node: SList, h: float, th: float) -> bool:
    eff = node.first("effects")
    font = eff.first("font") if eff is not None else None
    if font is None:
        return False
    size = font.first("size")
    thick = font.first("thickness")
    changed = False
    if size is not None and (abs(_f(size.value(0)) - h) > 1e-4 or abs(_f(size.value(1)) - h) > 1e-4):
        size.set_value(0, h)
        size.set_value(1, h)
        changed = True
    if thick is not None and abs(_f(thick.value(0)) - th) > 1e-4:
        thick.set_value(0, th)
        changed = True
    return changed


@fixer("fp-text-size", "footprint")
def fix_fp_text_size(lib: Library, fp: Footprint) -> list[str]:
    mn = lib.cfg["footprint"]["style"]["min_text_height"]
    changes = []
    h = None
    for n in fp.node.lists():
        if n.head not in ("property", "fp_text"):
            continue
        eff = n.first("effects")
        font = eff.first("font") if eff is not None else None
        size = font.first("size") if font is not None else None
        if size is None or _f(size.value(0)) >= mn - 1e-4:
            continue
        if h is None:
            h = fab_text_height(lib, fp)
        old = size.value(0)
        if _set_font(n, h, round(h * 0.15, 3)):
            changes.append(f"{n.value(0) if n.head == 'property' else n.value(1)} text {old} -> {fmt_num(h)} mm")
    return changes


@fixer("fp-reference", "footprint")
def fix_fp_reference(lib: Library, fp: Footprint) -> list[str]:
    st = lib.cfg["footprint"]["style"]
    for n in fp.node.lists():
        is_ref = (n.head == "property" and n.value(0) == "Reference") or (n.head == "fp_text" and n.value(0) == "reference")
        if is_ref and (n.get("layer") or "").endswith("SilkS"):
            if _set_font(n, st["reference_size"], st["reference_thickness"]):
                return [f"REF** text -> {fmt_num(st['reference_size'])} mm / {fmt_num(st['reference_thickness'])} mm"]
    return []


@fixer("model-path", "footprint")
def fix_model_paths(lib: Library, fp: Footprint) -> list[str]:
    """Point models at an existing lower-case .step file of the same name in our 3dshapes folder."""
    prefix, ext = lib.cfg["models"]["prefix"], lib.cfg["models"]["extension"]
    changes = []
    for m in fp.node.lists("model"):
        path = m.value(0, "")
        if path.startswith("kicad-embed://"):
            continue
        fname = path.replace("\\", "/").rsplit("/", 1)[-1]
        stem = fname.rsplit(".", 1)[0]
        target = stem + ext
        in_lib = lib.model_file_for(path) is not None
        is_ours = in_lib or "/!fablabs-kicad-library.3dshapes/" in path.replace("\\", "/")
        if not is_ours:
            continue   # stock KiCad models are handled by vendor-stock
        if target in lib.model_files and path != prefix + target:
            m.set_value(0, prefix + target, string=True)
            changes.append(f"model {fname} -> {prefix}{target}")
    return changes


# =========================================================================== blocks

@fixer("block-fp-line-width", "block")
def fix_block_fp_widths(lib: Library, block, write: bool) -> list[str]:
    from . import sexpr

    path = block.path / f"{block.name}.kicad_pcb"
    if not path.exists():
        return []
    doc = sexpr.load(path)
    total: dict[str, int] = {}
    for fp in doc.root.lists("footprint"):
        for k, v in normalise_widths(lib, fp).items():
            total[k] = total.get(k, 0) + v
    if total and write:
        sexpr.save(doc, path)
    want = standard_widths(lib)
    return [f"{path.name}: footprint {k} line width -> {fmt_num(want[k])} ({v} lines)" for k, v in total.items()]


@fixer("block-stray-files", "block")
def fix_block_stray(lib: Library, block, write: bool) -> list[str]:
    changes = []
    for p in block.stray:
        changes.append(f"delete {p.name}")
        if write:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    return changes


# =========================================================================== driver

def apply(lib: Library, rules: list[str] | None, only, write: bool) -> dict[Path, list[str]]:
    """Run every fixer (optionally only some rules / items). Returns {path: [changes]}."""
    results: dict[Path, list[str]] = {}
    selected = [fx for fx in FIXERS if rules is None or any(fx.rule == r or fx.rule.startswith(r.rstrip("*")) for r in rules)]

    for kind, objs in (("symbol", lib.symbols.values()), ("footprint", lib.footprints.values())):
        for obj in objs:
            if only and not only(obj.name):
                continue
            changes = []
            for fx in selected:
                if fx.kind == kind:
                    changes += fx.func(lib, obj)
            if changes:
                results[obj.path] = changes
                if write and any(not c.startswith("CONFLICT") for c in changes):
                    obj.save()
    for block in lib.blocks:
        if only and not only(block.name):
            continue
        changes = []
        for fx in selected:
            if fx.kind == "block":
                changes += fx.func(lib, block, write)
        if changes:
            results[block.path] = changes
    return results
