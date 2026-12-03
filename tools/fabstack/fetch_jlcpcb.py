"""Download every JLCPCB impedance-controlled stackup and write fabs/jlcpcb/stackups-impedance.toml.

    python tools/fabstack fetch             # dry run: fetch and report what changed, write nothing
    python tools/fabstack fetch --write

JLC publishes its stackups only through the API its order page uses (the public impedance
page shows the 1.6 mm, 1 oz / 0.5 oz ones). We ask it once per layer count, board
thickness and copper weight, slowly, and keep only the layer thicknesses and materials.
JLC's raw answers are not stored in the repository; pass --raw DIR to keep them for
checking. Entries that are incomplete or don't add up are skipped and reported, never
guessed.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

URL = "https://cart.jlcpcb.com/api/overseas-shop-cart/v1/shoppingCart/getImpedanceTemplateSettings"
PAGE = "https://jlcpcb.com/impedance"
USER_AGENT = "fabstack/1.0 (KiCad library stackup tool)"

# Board thicknesses to ask about per layer count (a superset of JLC's order form; absent ones just return nothing).
THICKNESSES = {
    4: [0.6, 0.8, 1.0, 1.2, 1.6, 2.0], 6: [0.8, 1.0, 1.2, 1.6, 2.0, 2.5], 8: [0.8, 1.0, 1.2, 1.6, 2.0, 2.5],
    10: [1.0, 1.2, 1.6, 2.0, 2.5], 12: [1.2, 1.6, 2.0, 2.5], 14: [1.6, 2.0, 2.5], 16: [1.6, 2.0, 2.5],
    18: [2.0, 2.5], 20: [2.0, 2.5], 22: [2.5, 3.0], 24: [2.5, 3.2], 26: [2.5, 3.5], 28: [3.0, 4.0],
    30: [3.0, 4.0], 32: [3.0, 3.2, 4.5],
}
OUTER_OZ = [1, 2]
INNER_OZ = [0.5, 1, 2]
DELAY = 1.0                     # seconds between requests

_THICK = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:mm)?\s*$")


class BadTemplate(Exception):
    pass


def _mm(text, what: str) -> float:
    m = _THICK.match(str(text or ""))
    if not m or float(m.group(1)) <= 0:
        raise BadTemplate(f"{what} thickness {text!r} is not a number")
    return float(m.group(1))


@dataclass
class Fetched:
    id: str
    layers: int
    thickness: float
    outer_oz: float
    inner_oz: float
    default: bool
    copper: list[float]
    dielectrics: list[tuple[str, list[tuple[str, float]]]]     # (type, [(material, mm)])
    notes: list[str] = field(default_factory=list)

    def key(self):
        return (self.copper, self.dielectrics)


def parse_template(t: dict, outer_oz: float, inner_oz: float) -> Fetched:
    """One JLC template -> copper layers and the dielectrics between them."""
    layers = int(t["stencilLayer"])
    copper: list[float] = []
    groups: list[list[tuple[str, float]]] = []
    current: list[tuple[str, float]] | None = None
    notes = []

    def add_copper(mm: float) -> None:
        nonlocal current
        if current is not None:
            groups.append(current)
        copper.append(mm)
        current = []

    def add_ply(material: str, mm: float) -> None:
        if current is None:
            raise BadTemplate("a dielectric comes before the top copper layer")
        current.append((material, mm))

    for lam in sorted(t.get("iaminationList") or [], key=lambda x: x.get("sort", 0)):
        if lam.get("deleteFlag"):
            continue
        c = json.loads(lam.get("content") or "{}")
        kind = lam.get("iaminationType")
        if kind == 1:                                   # copper foil
            if c.get("lineMaterialType", "Copper") != "Copper":
                raise BadTemplate(f"layer of material {c.get('lineMaterialType')!r} where copper was expected")
            add_copper(_mm(c.get("LineThickness"), "copper"))
        elif kind == 2:                                 # prepreg (sometimes a core written as a prepreg)
            raw = (c.get("preMaterialType") or "").strip()
            mat, _, count = raw.partition("*")
            mat, count = mat.strip(), count.strip()
            if count == "!":
                count = "1"
                notes.append("JLC wrote the prepreg count as '!' (taken as 1)")
            if count and count != "1":
                raise BadTemplate(f"prepreg {raw!r}: counts above 1 are not handled")
            if mat in ("", "Core") or mat.upper().startswith("S1000"):
                mat = "core"
            add_ply(mat, _mm(c.get("preThickness"), f"prepreg {raw or '(no material)'}"))
        elif kind == 3:                                 # core with its copper layers
            i = 1
            while f"coreBoardMaterialType{i}" in c:
                mtype = c[f"coreBoardMaterialType{i}"]
                mm = _mm(c.get(f"coreBoardThickness{i}"), f"core part {i} ({mtype})")
                if mtype == "Copper":
                    add_copper(mm)
                elif mtype == "Core":
                    add_ply("core", mm)
                else:
                    raise BadTemplate(f"core part of unknown material {mtype!r}")
                i += 1
        elif kind == 9:                                 # bare core (no copper) between two prepregs
            if c.get("lightPlateMaterialType", "Core") != "Core":
                raise BadTemplate(f"bare core of material {c.get('lightPlateMaterialType')!r}")
            add_ply("core", _mm(c.get("lightPlateThickness"), "bare core"))
        else:
            raise BadTemplate(f"unknown layer type {kind!r}")
    if current:
        raise BadTemplate("dielectric below the bottom copper layer")
    if len(copper) != layers:
        raise BadTemplate(f"{len(copper)} copper layers for a {layers}-layer stackup")
    if any(not g for g in groups):
        raise BadTemplate("two copper layers with nothing between them")
    nominal = float(t["stencilPly"])
    total = sum(copper) + sum(mm for g in groups for _, mm in g)
    tol = max(0.1 * nominal, 0.1)                       # JLC: +-10 % (>= 1 mm), +-0.1 mm below
    if abs(total - nominal) > tol + 0.05:
        raise BadTemplate(f"layers add up to {total:.3f} mm, not {nominal} mm")
    diel = [("core" if any(m == "core" for m, _ in g) else "prepreg", g) for g in groups]
    return Fetched(str(t.get("templateName") or "").strip(), layers, nominal, outer_oz, inner_oz,
                   bool(t.get("defaultFlag")), copper, diel, notes)


def fetch_one(layers: int, thickness: float, outer: float, inner: float, timeout: int = 30) -> list[dict] | None:
    body = json.dumps({"cuprumThickness": outer, "insideCuprumThickness": inner,
                       "stencilLayer": layers, "stencilPly": thickness}).encode()
    req = urllib.request.Request(URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        answer = json.loads(r.read().decode("utf-8"))
    if answer.get("code") != 200:
        return None
    return answer.get("data") or None


def raw_file_name(layers: int, thickness: float, outer: float, inner: float) -> str:
    return f"{layers}L_{thickness}mm_{outer}-{inner}oz.json"


def from_raw(raw_dir: Path):
    """A `fetch` that reads answers saved earlier with --raw instead of asking JLC."""
    def fetch(layers: int, thickness: float, outer: float, inner: float) -> list[dict] | None:
        f = Path(raw_dir) / raw_file_name(layers, thickness, outer, inner)
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    return fetch


@dataclass
class Result:
    stackups: list[Fetched]
    skipped: list[str]
    asked: int
    answered: int
    when: str


def fetch_all(layers: list[int] | None = None, raw_dir: Path | None = None, log=print,
              fetch=fetch_one, delay: float = DELAY, when: str | None = None) -> Result:
    out: dict[str, Fetched] = {}
    skipped: list[str] = []
    asked = answered = 0
    if raw_dir:
        raw_dir.mkdir(parents=True, exist_ok=True)
    for n in layers or sorted(THICKNESSES):
        for th in THICKNESSES[n]:
            for outer in OUTER_OZ:
                for inner in INNER_OZ:
                    if asked and delay:
                        time.sleep(delay)
                    asked += 1
                    try:
                        templates = fetch(n, th, outer, inner)
                    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
                        skipped.append(f"{n}L {th} mm {outer}/{inner} oz: request failed ({e})")
                        continue
                    if not templates:
                        continue
                    answered += 1
                    if raw_dir:
                        (raw_dir / raw_file_name(n, th, outer, inner)).write_text(
                            json.dumps(templates, indent=1, ensure_ascii=False), encoding="utf-8")
                    log(f"{n}L {th} mm {outer}/{inner} oz: {len(templates)} stackups")
                    parsed = []
                    for t in templates:
                        name = str(t.get("templateName") or "?")
                        if not t.get("enableFlag", True):
                            skipped.append(f"{name}: marked disabled by JLC")
                            continue
                        try:
                            parsed.append(parse_template(t, outer, inner))
                        except (BadTemplate, KeyError, ValueError, TypeError) as e:
                            skipped.append(f"{name} ({n}L {th} mm {outer}/{inner} oz): {e}")
                    named = {f.id: f for f in parsed if not f.default}
                    for f in parsed:
                        if not f.default:
                            continue
                        twin = named.get(f.id)
                        if twin is not None and twin.key() == f.key():
                            twin.default = True             # "No requirement" is this named stackup
                        else:
                            prefix = f.id.split("-")[0] if f.id.startswith("JLC") else ""
                            f.id = (prefix or f"JLC-{n}L-{th:g}mm-{outer:g}-{inner:g}oz") + "-NOREQ"
                            named[f.id] = f
                    for f in named.values():
                        if f.id in out and out[f.id].key() != f.key():
                            skipped.append(f"{f.id}: JLC lists it twice with different layers; kept the first")
                            continue
                        out.setdefault(f.id, f)
    when = when or _dt.date.today().isoformat()
    order = sorted(out.values(), key=lambda f: (f.layers, f.thickness, f.outer_oz, f.inner_oz, not f.default, f.id))
    return Result(order, skipped, asked, answered, when)


def _n(x: float) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".")


def to_toml(res: Result) -> str:
    lines = [
        "# JLCPCB impedance-controlled stackups: GENERATED by `python tools/fabstack fetch --write`.",
        "# Do not edit by hand; re-fetch instead. Materials and 2-layer boards are in stackups.toml.",
        "#",
        f"# Source: the stackup data behind {PAGE} (JLC's order-page API), fetched {res.when}.",
        f"# {len(res.stackups)} stackups from {res.answered} layer/thickness/copper combinations "
        f"({res.asked} asked).",
        "# `default = true` marks JLC's \"No requirement\" stackup for that layer count, thickness and copper;",
        "# where it matches no named stackup its id ends in -NOREQ (order it with \"No requirement\").",
        "# Thicknesses in mm, as JLC states them after lamination; copper top to bottom.",
    ]
    if res.skipped:
        lines.append("#")
        lines.append("# Skipped (incomplete or inconsistent in JLC's data):")
        lines += [f"#   {s}" for s in res.skipped]
    lines += ["", f'source = "{PAGE}"', f'fetched_on = "{res.when}"', ""]
    for f in res.stackups:
        lines += ["[[stackup]]", f'id = "{f.id}"', f"layers = {f.layers}", f"thickness = {_n(f.thickness)}",
                  f"outer_oz = {_n(f.outer_oz)}", f"inner_oz = {_n(f.inner_oz)}"]
        if f.default:
            lines.append("default = true")
        if f.notes:
            lines.append(f"note = {json.dumps('; '.join(f.notes))}")
        lines.append("copper = [" + ", ".join(_n(c) for c in f.copper) + "]")
        lines.append("dielectrics = [")
        for typ, plies in f.dielectrics:
            p = ", ".join(f'["{m}", {_n(t)}]' for m, t in plies)
            lines.append(f'  {{ type = "{typ}", plies = [{p}] }},')
        lines += ["]", ""]
    return "\n".join(lines)
