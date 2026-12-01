"""Read-only views (plus a few edit helpers) over library files."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import sexpr
from .sexpr import Document, SList

GRAPHIC_KINDS = ("rectangle", "polyline", "circle", "arc", "bezier", "text", "text_box")
FP_GRAPHIC_KINDS = ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve")


def _f(x: str | None, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _hidden(node: SList) -> bool:
    """True if a property/text node is hidden (KiCad 8+ ``(hide yes)`` or legacy ``hide`` atom)."""
    h = node.first("hide")
    if h is not None:
        return h.value(0, "yes") == "yes"
    eff = node.first("effects")
    if eff is not None:
        h = eff.first("hide")
        if h is not None:
            return h.value(0, "yes") == "yes"
        if any(a.text == "hide" for a in eff.atoms()):
            return True
    return any(a.text == "hide" for a in node.atoms())


def _font(node: SList) -> tuple[float, float, float | None] | None:
    eff = node.first("effects")
    font = eff.first("font") if eff is not None else None
    if font is None:
        return None
    size = font.first("size")
    if size is None:
        return None
    th = font.get("thickness")
    return _f(size.value(0)), _f(size.value(1)), (_f(th) if th is not None else None)


def _stroke_width(node: SList) -> float | None:
    st = node.first("stroke")
    if st is not None:
        w = st.get("width")
        return _f(w) if w is not None else None
    w = node.get("width")
    return _f(w) if w is not None else None


# --------------------------------------------------------------------------- symbols

@dataclass
class Field:
    name: str
    value: str
    node: SList
    hidden: bool
    font: tuple | None


@dataclass
class Pin:
    etype: str
    shape: str
    x: float
    y: float
    angle: float
    length: float
    name: str
    number: str
    hidden: bool
    font_sizes: list


@dataclass
class Graphic:
    kind: str
    stroke: float | None
    fill: str | None
    node: SList
    size: tuple[float, float] | None = None   # rectangle w,h


@dataclass
class Symbol:
    path: Path
    doc: Document
    lib: SList          # (kicad_symbol_lib ...)
    node: SList         # (symbol "name" ...)
    symbol_count: int

    @property
    def name(self) -> str:
        return self.node.value(0, "")

    @property
    def file_stem(self) -> str:
        return self.path.name[: -len(".kicad_sym")]

    @property
    def extends(self) -> str | None:
        return self.node.get("extends")

    @property
    def is_base(self) -> bool:
        return self.name.startswith("!")

    @property
    def is_power(self) -> bool:
        return self.node.first("power") is not None

    @property
    def version(self) -> str | None:
        return self.lib.get("version")

    @property
    def generator_version(self) -> str | None:
        return self.lib.get("generator_version")

    @property
    def fields(self) -> list[Field]:
        out = []
        for p in self.node.lists("property"):
            out.append(Field(p.value(0, ""), p.value(1, ""), p, _hidden(p), _font(p)))
        return out

    def field(self, name: str) -> str | None:
        for p in self.node.lists("property"):
            if p.value(0) == name:
                return p.value(1, "")
        return None

    def field_node(self, name: str) -> SList | None:
        for p in self.node.lists("property"):
            if p.value(0) == name:
                return p
        return None

    @property
    def units(self) -> list[SList]:
        return list(self.node.lists("symbol"))

    @property
    def pins(self) -> list[Pin]:
        out = []
        for unit in self.units:
            for p in unit.lists("pin"):
                vals = p.values()
                at = p.first("at")
                nm, num = p.first("name"), p.first("number")
                sizes = [f[:2] for f in (_font(nm) if nm is not None else None, _font(num) if num is not None else None) if f]
                out.append(Pin(
                    etype=vals[0] if vals else "",
                    shape=vals[1] if len(vals) > 1 else "",
                    x=_f(at.value(0)) if at else 0.0,
                    y=_f(at.value(1)) if at else 0.0,
                    angle=_f(at.value(2)) if at else 0.0,
                    length=_f(p.get("length")),
                    name=nm.value(0, "") if nm is not None else "",
                    number=num.value(0, "") if num is not None else "",
                    hidden=_hidden(p),
                    font_sizes=sizes,
                ))
        return out

    @property
    def graphics(self) -> list[Graphic]:
        out = []
        for unit in self.units:
            for g in unit.items:
                if isinstance(g, SList) and g.head in GRAPHIC_KINDS:
                    fill = g.first("fill")
                    size = None
                    if g.head == "rectangle":
                        s, e = g.first("start"), g.first("end")
                        if s is not None and e is not None:
                            size = (abs(_f(e.value(0)) - _f(s.value(0))), abs(_f(e.value(1)) - _f(s.value(1))))
                    out.append(Graphic(g.head, _stroke_width(g), fill.get("type") if fill is not None else None, g, size))
        return out

    @property
    def pin_name_offset(self) -> float | None:
        pn = self.node.first("pin_names")
        if pn is None:
            return None
        off = pn.get("offset")
        return _f(off) if off is not None else None

    def text_sizes(self) -> list[tuple[float, float]]:
        """Every font size used by fields, pins and graphic text in this symbol."""
        sizes = []
        for n in self.node.walk():
            if n.head == "font":
                s = n.first("size")
                if s is not None:
                    sizes.append((_f(s.value(0)), _f(s.value(1))))
        return sizes

    def save(self) -> None:
        sexpr.save(self.doc, self.path)


def load_symbol(path: Path) -> Symbol:
    doc = sexpr.load(path)
    lib = doc.root
    syms = list(lib.lists("symbol"))
    if not syms:
        raise ValueError(f"{path.name}: no symbol in file")
    return Symbol(path, doc, lib, syms[0], len(syms))


# --------------------------------------------------------------------------- footprints

@dataclass
class FpText:
    kind: str          # "property" or "fp_text"
    name: str          # property name, or fp_text type (user/reference/value)
    text: str
    layer: str
    font: tuple | None
    hidden: bool


@dataclass
class FpGraphic:
    kind: str
    layer: str
    width: float | None


@dataclass
class Footprint:
    path: Path
    doc: Document

    @property
    def node(self) -> SList:
        return self.doc.root

    @property
    def name(self) -> str:
        return self.node.value(0, "")

    @property
    def file_stem(self) -> str:
        return self.path.name[: -len(".kicad_mod")]

    @property
    def version(self) -> str | None:
        return self.node.get("version")

    @property
    def generator_version(self) -> str | None:
        return self.node.get("generator_version")

    def field(self, name: str) -> str | None:
        for p in self.node.lists("property"):
            if p.value(0) == name:
                return p.value(1, "")
        return None

    @property
    def description(self) -> str:
        return self.field("Description") or self.node.get("descr") or ""

    @property
    def attrs(self) -> list[str]:
        a = self.node.first("attr")
        return a.values() if a is not None else []

    @property
    def texts(self) -> list[FpText]:
        out = []
        for n in self.node.items:
            if not isinstance(n, SList):
                continue
            if n.head == "property":
                out.append(FpText("property", n.value(0, ""), n.value(1, ""), n.get("layer", default=""), _font(n), _hidden(n)))
            elif n.head == "fp_text":
                out.append(FpText("fp_text", n.value(0, ""), n.value(1, ""), n.get("layer", default=""), _font(n), _hidden(n)))
        return out

    @property
    def graphics(self) -> list[FpGraphic]:
        return [FpGraphic(n.head, n.get("layer", default=""), _stroke_width(n))
                for n in self.node.lists() if n.head in FP_GRAPHIC_KINDS]

    @property
    def pads(self) -> list[SList]:
        return list(self.node.lists("pad"))

    @property
    def models(self) -> list[str]:
        return [m.value(0, "") for m in self.node.lists("model")]

    def layers_used(self) -> set[str]:
        return {n.get("layer") for n in self.node.lists() if n.get("layer")}

    def save(self) -> None:
        sexpr.save(self.doc, self.path)


def load_footprint(path: Path) -> Footprint:
    return Footprint(path, sexpr.load(path))


# --------------------------------------------------------------------------- design blocks

@dataclass
class Block:
    path: Path                      # the .kicad_block directory
    meta: dict = field(default_factory=dict)
    lib_ids: list[str] = field(default_factory=list)
    footprints: list[str] = field(default_factory=list)
    stray: list[Path] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.path.name[: -len(".kicad_block")]


STRAY_PATTERNS = (re.compile(r"^\.history$"), re.compile(r".*-backups$"), re.compile(r".*\.bak$"),
                  re.compile(r".*-bak$"), re.compile(r"^~.*\.lck$"), re.compile(r"^_autosave-.*"))


def load_block(path: Path) -> Block:
    b = Block(path)
    js = path / f"{b.name}.json"
    if js.exists():
        try:
            b.meta = json.loads(js.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            b.meta = {"_error": "invalid JSON"}
    sch = path / f"{b.name}.kicad_sch"
    if sch.exists():
        root = sexpr.load(sch).root
        for sym in root.lists("symbol"):            # placed symbols (lib cache is under lib_symbols)
            lid = sym.get("lib_id")
            if lid:
                b.lib_ids.append(lid)
            for p in sym.lists("property"):
                if p.value(0) == "Footprint" and p.value(1):
                    b.footprints.append(p.value(1))
    for child in path.iterdir():
        if any(p.match(child.name) for p in STRAY_PATTERNS):
            b.stray.append(child)
    return b
