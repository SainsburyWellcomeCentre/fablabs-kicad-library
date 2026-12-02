"""JLCPCB / LCSC part data for ``jlc-enrich`` and ``new-passive``.

JLCPCB has no public parts API, so two public, account-free sources are used:

* **jlcsearch.tscircuit.com** - built from the yaqwsx/jlcparts database of the
  JLCPCB parts library: JLCPCB category, Basic/Preferred flags and parametric
  search for resistors and capacitors.
* **LCSC product detail** - the JSON behind lcsc.com product pages
  (LCSC is JLCPCB's parts supplier): manufacturer, datasheet PDF, package,
  electrical parameters, stock and lifecycle.

Both are unofficial and can change without notice. Every response is cached in
``.cache/jlc/`` (gitignored), so repeated runs are fast and ``--offline`` works
from the cache. Only JLCPCB/LCSC part numbers and MPNs are ever sent.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import __version__
from .rules import normalize_category

USER_AGENT = f"fablib/{__version__} (KiCad library tool)"
JLCSEARCH = "https://jlcsearch.tscircuit.com"
LCSC_DETAIL = "https://wmsc.lcsc.com/ftps/wm/product/detail?productCode={code}"
CODE_RE = re.compile(r"^C\d+$")


class JLCError(Exception):
    pass


# --------------------------------------------------------------------------- part record

@dataclass
class Part:
    code: str                                   # JLCPCB / LCSC part number, e.g. C25804
    mpn: str = ""
    manufacturer: str = ""
    datasheet: str = ""
    category: str = ""                          # JLCPCB "Category / Subcategory", normalised
    package: str = ""
    description: str = ""                       # supplier's one-line description
    params: dict = field(default_factory=dict)  # LCSC parameter name -> value
    stock: int | None = None                    # LCSC stock
    lifecycle: str = ""                         # LCSC productCycle ("normal", ...)
    pcba_type: str = ""                         # Basic / Preferred / Extended; "" = not in the JLCPCB library
    in_jlc: bool = False                        # listed in the JLCPCB parts library
    in_lcsc: bool = False

    def param(self, *names: str) -> str:
        """First non-empty parameter among ``names`` (case-insensitive)."""
        lower = {k.lower(): v for k, v in self.params.items()}
        for n in names:
            v = (lower.get(n.lower()) or "").strip()
            if v and v != "-":
                return v
        return ""


# --------------------------------------------------------------------------- client

class JLC:
    """Cached lookups. ``opener(url) -> parsed JSON`` can be injected for tests."""

    def __init__(self, cache_dir: Path, *, refresh: bool = False, offline: bool = False,
                 max_age_days: float = 14, opener: Callable[[str], object] | None = None, delay: float = 0.3):
        self.cache_dir = Path(cache_dir)
        self.refresh = refresh
        self.offline = offline
        self.max_age = max_age_days * 86400
        self.opener = opener
        self.delay = delay
        self._last = 0.0

    # -- transport ------------------------------------------------------------
    def _cache_path(self, url: str) -> Path:
        q = urllib.parse.urlsplit(url)
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{q.netloc.split('.')[0]}_{q.path.strip('/')}_{q.query}")[:90]
        return self.cache_dir / f"{slug}_{hashlib.sha1(url.encode()).hexdigest()[:8]}.json"

    def get(self, url: str):
        path = self._cache_path(url)
        if path.exists() and not self.refresh:
            if self.offline or time.time() - path.stat().st_mtime < self.max_age:
                return json.loads(path.read_text(encoding="utf-8"))["data"]
        if self.offline:
            raise JLCError(f"not in the cache (offline): {url}")
        data = self._fetch(url)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"url": url, "fetched": time.strftime("%Y-%m-%d %H:%M:%S"), "data": data},
                                   ensure_ascii=False), encoding="utf-8")
        return data

    def _fetch(self, url: str):
        if self.opener is not None:
            return self.opener(url)
        wait = self._last + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode("utf-8")
        except OSError as e:
            raise JLCError(f"{urllib.parse.urlsplit(url).netloc}: {e}") from e
        finally:
            self._last = time.monotonic()
        try:
            return json.loads(body)
        except json.JSONDecodeError as e:
            raise JLCError(f"{urllib.parse.urlsplit(url).netloc}: not JSON") from e

    # -- lookups ----------------------------------------------------------------
    def part(self, code: str) -> Part | None:
        """Everything known about one JLCPCB part number, or None if neither source knows it."""
        code = code.strip().upper()
        if not CODE_RE.match(code):
            raise JLCError(f"not a JLCPCB part number: {code!r}")
        p = Part(code)

        rows = (self.get(f"{JLCSEARCH}/components/list.json?search={code}") or {}).get("components", [])
        row = next((r for r in rows if f"C{r.get('lcsc')}" == code), None)
        if row:
            p.in_jlc = True
            p.mpn = row.get("mfr") or ""
            p.package = row.get("package") or ""
            p.description = re.sub(r"\s*ROHS$", "", row.get("description") or "")
            p.category = normalize_category("/".join(x for x in (row.get("category"), row.get("subcategory")) if x))
            p.pcba_type = "Basic" if row.get("is_basic") else "Preferred" if row.get("is_preferred") else "Extended"

        d = self.get(LCSC_DETAIL.format(code=code))
        res = d.get("result") if isinstance(d, dict) else None
        if isinstance(res, dict) and res.get("productCode", "").upper() == code:
            p.in_lcsc = True
            p.mpn = p.mpn or res.get("productModel") or ""
            p.manufacturer = res.get("brandNameEn") or ""
            p.datasheet = res.get("pdfUrl") or ""
            p.package = p.package or res.get("encapStandard") or ""
            p.description = res.get("productDescEn") or res.get("productIntroEn") or p.description
            p.params = {x.get("paramNameEn"): x.get("paramValueEn") for x in res.get("paramVOList") or []
                        if x.get("paramNameEn")}
            p.stock = res.get("stockNumber")
            p.lifecycle = res.get("productCycle") or ""
            if not p.category:
                p.category = normalize_category(f"{res.get('parentCatalogName') or ''}/{res.get('catalogName') or ''}")
        if not (p.in_jlc or p.in_lcsc):
            return None
        return p

    def search(self, text: str) -> list[dict]:
        """JLCPCB parts whose number/MPN/description match ``text`` (jlcsearch rows)."""
        q = urllib.parse.quote(text)
        return (self.get(f"{JLCSEARCH}/components/list.json?search={q}") or {}).get("components", [])

    def resistors(self, package: str, ohms: float, basic_only: bool) -> list[dict]:
        url = f"{JLCSEARCH}/resistors/list.json?package={urllib.parse.quote(package)}&resistance={_num(ohms)}"
        return (self.get(url + ("&is_basic=true" if basic_only else "")) or {}).get("resistors", [])

    def capacitors(self, package: str, farads: float, basic_only: bool) -> list[dict]:
        url = f"{JLCSEARCH}/capacitors/list.json?package={urllib.parse.quote(package)}&capacitance={_num(farads)}"
        return (self.get(url + ("&is_basic=true" if basic_only else "")) or {}).get("capacitors", [])


def _num(x: float) -> str:
    s = f"{x:.15f}".rstrip("0").rstrip(".")
    return s or "0"


# --------------------------------------------------------------------------- values

SI = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "": 1.0,
      "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}


def parse_si(text: str) -> float | None:
    """'4.7kΩ' -> 4700, '100nF' -> 1e-7, '1.04A' -> 1.04, '4k7' -> 4700, '2u2' -> 2.2e-6, '49R9' -> 49.9."""
    t = text.strip().replace(" ", "")
    m = re.match(r"^(\d+)([fpnuµμmkKMGR])(\d+)", t)               # RKM: 4k7, 2u2, 49R9
    if m:
        mult = 1.0 if m.group(2) == "R" else SI[m.group(2)]
        return float(f"{m.group(1)}.{m.group(3)}") * mult
    m = re.match(r"^(\d+(?:\.\d+)?)([fpnuµμmkKMG]?)", t)
    if not m:
        return None
    return float(m.group(1)) * SI[m.group(2)]


def _mantissa(x: float) -> str:
    s = f"{x:.4g}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def rkm(value: float, kind: str) -> str:
    """IEC 60062 'RKM' value code used in part names: R 4k7 / 49R9 / 120m, C 2u2 / 100n / 3p3, L 3u3."""
    if kind == "R":
        if value == 0:
            return "0R"
        steps = [(1e6, "M"), (1e3, "k"), (1.0, "R"), (1e-3, "m")]
    else:                                   # C (farads), L (henries)
        steps = [(1e-3, "m"), (1e-6, "u"), (1e-9, "n"), (1e-12, "p"), (1e-15, "f")]
    for mult, letter in steps:
        if value >= mult * 0.9999:
            break
    x = round(value / mult, 6)
    s = _mantissa(x)
    if "." in s:
        whole, frac = s.split(".")
        return f"{whole}{letter}{frac}"
    return f"{s}{letter}"


def volts_code(text: str) -> str:
    """'16V' -> '16V', '6.3V' -> '6V3'."""
    v = parse_si(text)
    if v is None:
        return ""
    s = _mantissa(v)
    return s.replace(".", "V") if "." in s else f"{s}V"


def dielectric(text: str) -> str:
    t = text.strip().upper().replace("O", "0")
    if t in ("NP0", "C0G", "C0G(NP0)", "NP0(C0G)", "C0G/NP0", "NP0/C0G"):
        return "C0G"
    return text.strip().upper()


def tolerance_pct(text: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    return float(m.group(1)) if m else None


# --------------------------------------------------------------------------- descriptions

def _film(p: Part) -> str:
    t = re.sub(r"\s*Resistors?$", "", p.param("Type"), flags=re.I)
    return t


def _cap_type(p: Part) -> str:
    c = p.category.lower()
    for needle, name in (("ceramic", "MLCC"), ("tantalum", "Tantalum"), ("polymer", "Polymer"),
                         ("aluminum electrolytic", "Aluminium Electrolytic"), ("film", "Film")):
        if needle in c:
            return name
    return ""


def _package(p: Part) -> str:
    return re.sub(r"\s*,\s*", " ", p.package).strip()


def _p(*names: str) -> Callable[[Part], str]:
    return lambda part: part.param(*names)


# Placeholder names as written in the base symbols' Description templates (case-insensitive).
PLACEHOLDERS: dict[str, Callable[[Part], str]] = {
    "package": _package,
    "resistance": _p("Resistance"),
    "resistance ω": _p("Resistance"),
    "±% range": _p("Tolerance"),
    "tolerance": _p("Tolerance"),
    "±ppm/℃": _p("Temperature Coefficient"),
    "temperature coefficient": _p("Temperature Coefficient"),
    "film type": _film,
    "type": _cap_type,
    "capacitance": _p("Capacitance"),
    "voltage rating": _p("Voltage Rating", "Voltage Rated", "Rated Voltage"),
    "dielectric": lambda part: dielectric(part.param("Temperature Coefficient")) if part.param("Temperature Coefficient") else "",
    "inductance": _p("Inductance"),
    "current rating": _p("Current Rating", "Rated Current", "Current Rating (Max)"),
    "ω@100mhz": _p("Impedance @ Frequency"),
    "impedance": _p("Impedance @ Frequency"),
    "colour": _p("Illumination Color", "Emitted Color"),
    "color": _p("Illumination Color", "Emitted Color"),
    "wavelength": _p("Peak Wavelength", "Dominant Wavelength", "Wavelength"),
    "spectral range": _p("Peak Wavelength", "Dominant Wavelength", "Wavelength"),
    "vf": _p("Voltage - Forward(Vf)", "Forward Voltage (Vf)", "Forward Voltage"),
    "if": _p("Forward Current"),
    "vr": _p("Reverse Voltage (Vr)", "Voltage - DC Reverse(Vr)", "Reverse Voltage"),
    # MOSFETs
    "vds": _p("Drain to Source Voltage", "Drain Source Voltage (Vdss)"),
    "id": _p("Current - Continuous Drain(Id)", "Continuous Drain Current (Id)"),
    "qg": _p("Gate Charge(Qg)", "Total Gate Charge (Qg@Vgs)"),
    "vgs": _p("Gate Threshold Voltage (Vgs(th))", "Gate Threshold Voltage (Vgs(th)@Id)"),
    "rds(on)": _p("RDS(on)", "Drain Source On Resistance (RDS(on)@Vgs,Id)"),
}


def unknown_placeholders(template: str) -> list[str]:
    """Placeholders in a template that fablib has no data source for."""
    return [n for n in re.findall(r"\{([^}]*)\}", template) if n.strip().lower() not in PLACEHOLDERS]


def build_description(template: str, part: Part) -> tuple[str, list[str]]:
    """Fill a base symbol's Description template from part data.

    The template is split on commas; a segment whose placeholder has no value for
    this part is dropped (e.g. ``{Dielectric}`` for an electrolytic). Returns the
    description and the placeholders that could not be filled. If the template
    uses a placeholder fablib does not know at all, nothing is generated.
    """
    unknown = unknown_placeholders(template)
    if unknown:
        return "", unknown
    out, missing = [], []
    for seg in (s.strip() for s in template.split(",")):
        names = re.findall(r"\{([^}]*)\}", seg)
        text, ok = seg, True
        for n in names:
            fn = PLACEHOLDERS.get(n.strip().lower())
            val = fn(part) if fn else ""
            if not val:
                ok = False
                missing.append(n)
                break
            text = text.replace("{" + n + "}", val)
        if ok and text:
            out.append(text)
    return ", ".join(out), missing


# --------------------------------------------------------------------------- passive names

# (category substring, base symbol) - first match wins.
BASE_BY_CATEGORY = [
    ("chip resistor", "!R"),
    ("multilayer ceramic", "!C"),
    ("ceramic capacitor", "!C"),
    ("aluminum electrolytic", "!C_polarised"),
    ("tantalum", "!C_polarised"),
    ("ferrite bead", "!FB"),
    ("inductor", "!L"),
    ("led indication", "!LED"),
]


def base_for(part: Part) -> str | None:
    c = part.category.lower()
    return next((base for needle, base in BASE_BY_CATEGORY if needle in c), None)


def _chip(package: str) -> str | None:
    m = re.match(r"^(\d{4,5})$", package.strip())
    return m.group(1) if m else None


def _dims(package: str) -> str:
    """'SMD,2.5x2mm' -> '2.5x2', 'SMD,D4xL6.1mm' -> '4x6.1', 'CASE-X-7343-43(mm)' -> '7343'."""
    m = re.search(r"D(\d+(?:\.\d+)?)\s*x\s*L(\d+(?:\.\d+)?)", package)
    if m:
        return f"{m.group(1)}x{m.group(2)}"
    m = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", package)
    if m:
        return f"{m.group(1)}x{m.group(2)}"
    m = re.search(r"\b(\d{4})\b", package)
    return m.group(1) if m else ""


def passive_name(part: Part, base: str) -> tuple[str, str]:
    """Library name and Value for a passive, following [names.derived]. ("", "") if unknown."""
    pkg = _chip(part.package)
    if base == "!R":
        ohms = parse_si(part.param("Resistance"))
        if ohms is None or not pkg:
            return "", ""
        val = rkm(ohms, "R")
        tol = tolerance_pct(part.param("Tolerance"))
        suffix = "" if tol in (None, 1.0) else f"_{_mantissa(tol)}%"
        return f"R_{pkg}_{val}{suffix}", val
    if base == "!C":
        f, v, d = parse_si(part.param("Capacitance")), volts_code(PLACEHOLDERS["voltage rating"](part)), \
            PLACEHOLDERS["dielectric"](part)
        if f is None or not (pkg and v and d):
            return "", ""
        val = rkm(f, "C")
        return f"C_{pkg}_{val}_{v}_{d}", val
    if base == "!C_polarised":
        f, v = parse_si(part.param("Capacitance")), volts_code(PLACEHOLDERS["voltage rating"](part))
        kind = "TAN" if "tantalum" in part.category.lower() else "AE"
        mount = "THT" if "through hole" in part.package.lower() else "SMD"
        dims = _dims(part.package)
        if f is None or not (v and dims):
            return "", ""
        val = rkm(f, "C")
        return f"C_{kind}_{mount}{dims}_{val}_{v}", val
    if base == "!L":
        h = parse_si(part.param("Inductance"))
        cur = part.param("Current Rating", "Rated Current").replace(" ", "")
        size = pkg or ("SMD" + _dims(part.package) if _dims(part.package) else "")
        if h is None or not (cur and size):
            return "", ""
        val = rkm(h, "C")
        return f"L_{size}_{val}_{cur}", val
    if base == "!FB":
        z = part.param("Impedance @ Frequency").split("@")[0]
        zv = parse_si(z)
        cur = part.param("Current Rating", "Rated Current").replace(" ", "")
        if zv is None or not (pkg and cur):
            return "", ""
        val = rkm(zv, "R").replace("R", "") if zv >= 1 else rkm(zv, "R")
        return f"FB_{pkg}_{val}_{cur}", val
    if base == "!LED":
        colour = part.param("Illumination Color", "Emitted Color").split()[-1:] or [""]
        if not (pkg and colour[0]):
            return "", ""
        return f"LED_{pkg}_{colour[0].lower()}", colour[0].lower()
    return "", ""
