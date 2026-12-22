"""2D Boundary Element Method (BEM) transmission-line impedance calculator.

Models the same Polar Si9000 cross-sections used by JLCPCB's impedance calculator
(trapezoidal etched copper + conformal solder mask on outer layers, offset
stripline on inner layers) with zero third-party dependencies:

  - ``CoatedMicrostrip1B``                        (single-ended outer microstrip)
  - ``DiffEdgeCoupledCoatedMicrostrip1B``         (differential outer microstrip)
  - ``CoatedCoplanarWaveguideWithLowerGnd1B``     (single-ended outer CPWG)
  - ``DiffCoatedCoplanarWaveguideWithLowerGnd1B`` (differential outer CPWG)
  - ``OffsetStripline1B1A``                       (single-ended inner stripline)
  - ``DiffOffsetStripline1B1A``                   (differential inner stripline)

All dimensions are passed in consistent length units (mm in ``fabstack``).
Benchmarked against JLCPCB's live Si9000 solver within < 0.75% impedance
error (~0.25% mean) and < 0.017 mm trace-width error across 2L/4L, 1oz/2oz,
microstrip, CPWG, differential, and stripline geometries.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .data import Data, Stackup

C0 = 299792458.0
EPS0 = 8.8541878128e-12
ETA0 = 1.0 / (C0 * EPS0)        # ~376.7303 ohm
TWO_PI = 2.0 * math.pi
FOUR_PI = 4.0 * math.pi
_GAUSS2 = (-0.5 / math.sqrt(3.0), 0.5 / math.sqrt(3.0))

# Process-wide cache: (outer_geometry_key, min_track_width) -> tuple[ImpedancePreset, ...]
_PRESET_CACHE: dict[tuple, tuple[ImpedancePreset, ...]] = {}


@dataclass(frozen=True)
class OuterGeometry:
    """Outer-layer (L1 ref L2) cross-section derived from a stackup and fab config."""
    h1: float           # dielectric height L1-L2 (mm)
    er1: float          # effective dielectric constant (mean across plies, matching JLC)
    t1: float           # etched copper thickness T1 (mm)
    etch_delta: float   # W1 - W2 (mm)
    c1: float           # solder mask above substrate (mm)
    c2: float           # solder mask above trace (mm)
    c3: float           # solder mask between traces (mm)
    c_er: float         # solder mask dielectric constant


@dataclass(frozen=True)
class StriplineGeometry:
    """Inner-layer offset stripline cross-section between two reference planes."""
    h1: float           # lower dielectric thickness (trace bottom to lower plane, mm)
    er1: float
    h2: float           # upper dielectric thickness (trace bottom to upper plane, mm)
    er2: float
    t1: float           # etched copper thickness T1 (mm)
    etch_delta: float   # W1 - W2 (mm)


@dataclass(frozen=True)
class ImpedancePreset:
    """One calculated impedance-controlled KiCad netclass preset."""
    name: str
    kind: str                   # "SE" | "CPWG" | "DIFF" | "DIFF_CPWG"
    target_ohms: float
    track_width: float          # mm (rounded to 0.001 mm)
    clearance: float            # mm (for CPWG / DIFF_CPWG, this is the coplanar gap D1)
    diff_pair_gap: float | None # mm (for DIFF / DIFF_CPWG, edge-to-edge gap S1)
    diff_pair_via_gap: float    # mm
    achieved_ohms: float        # impedance at the rounded track_width / gap
    description: str = ""

    def format_geometry(self) -> str:
        if self.kind == "DIFF_CPWG" and self.diff_pair_gap is not None:
            return f"W={self.track_width:.3f} mm, S={self.diff_pair_gap:.2f} mm, gap={self.clearance:.2f} mm"
        if self.kind == "DIFF" and self.diff_pair_gap is not None:
            return f"W={self.track_width:.3f} mm, S={self.diff_pair_gap:.2f} mm, cl={self.clearance:.2f} mm"
        if self.kind == "CPWG":
            return f"W={self.track_width:.3f} mm, gap={self.clearance:.2f} mm"
        return f"W={self.track_width:.3f} mm, cl={self.clearance:.2f} mm"


# --------------------------------------------------------------------------- 2D BEM core

def _prep_segs(segments: list[tuple[float, float, float, float, str, float, float]]):
    out = []
    for x1, y1, x2, y2, kind, v1, v2 in segments:
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 1e-12:
            continue
        tx, ty = dx / length, dy / length
        out.append((x1, y1, x2, y2, length, tx, ty,
                    0.5 * (x1 + x2), 0.5 * (y1 + y2), -ty, tx, kind, v1, v2))
    return out


def _pot_ms(x: float, y: float, x1: float, y1: float, length: float, tx: float, ty: float) -> float:
    """Exact integral of -1/(2*pi) * ln|r - r'| over a straight segment."""
    rx, ry = x - x1, y - y1
    xi1 = -(rx * tx + ry * ty)
    xi2 = xi1 + length
    v = -rx * ty + ry * tx
    v2 = v * v
    r1 = xi1 * xi1 + v2
    r2 = xi2 * xi2 + v2
    if abs(v) < 1e-12 * length:
        p1 = 0.5 * xi1 * math.log(r1) - xi1 if r1 > 0 else 0.0
        p2 = 0.5 * xi2 * math.log(r2) - xi2 if r2 > 0 else 0.0
    else:
        p1 = 0.5 * xi1 * math.log(r1) - xi1 + v * math.atan(xi1 / v)
        p2 = 0.5 * xi2 * math.log(r2) - xi2 + v * math.atan(xi2 / v)
    return -(p2 - p1) / TWO_PI


def _field_ms(x: float, y: float, x1: float, y1: float, length: float, tx: float, ty: float) -> tuple[float, float]:
    """Exact integral of (r - r') / (2*pi*|r - r'|^2) over a straight segment."""
    rx, ry = x - x1, y - y1
    xi1 = -(rx * tx + ry * ty)
    xi2 = xi1 + length
    v = -rx * ty + ry * tx
    v2 = v * v
    r1 = xi1 * xi1 + v2
    r2 = xi2 * xi2 + v2
    et = -0.5 * math.log(r2 / r1) if (r1 > 1e-24 and r2 > 1e-24) else 0.0
    en = 0.0 if abs(v) < 1e-12 * length else (math.atan(xi2 / v) - math.atan(xi1 / v))
    nx, ny = -ty, tx
    return (et * tx + en * nx) / TWO_PI, (et * ty + en * ny) / TWO_PI


def _solve_linear(A: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    M = [row + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        row_c = M[col]
        inv = 1.0 / row_c[col]
        for k in range(col, n + 1):
            row_c[k] *= inv
        for r in range(n):
            if r == col:
                continue
            row_r = M[r]
            f = row_r[col]
            if f:
                for k in range(col + 1, n + 1):
                    row_r[k] -= f * row_c[k]
                row_r[col] = 0.0
    return [M[i][n] for i in range(n)]


def _subdivide(x1: float, y1: float, x2: float, y2: float, n: int, grade: float = 1.0):
    if grade == 1.0 or n <= 1:
        ts = [i / n for i in range(n + 1)]
    elif grade > 1.0:
        s, step = [0.0], 1.0
        for _ in range(n):
            s.append(s[-1] + step)
            step *= grade
        ts = [v / s[-1] for v in s]
    else:
        g = 1.0 / grade
        s, step = [0.0], 1.0
        for _ in range(n):
            s.append(s[-1] + step)
            step *= g
        ts = [1.0 - v / s[-1] for v in reversed(s)]
    return [(x1 + (x2 - x1) * ts[i], y1 + (y2 - y1) * ts[i],
             x1 + (x2 - x1) * ts[i + 1], y1 + (y2 - y1) * ts[i + 1]) for i in range(n)]


def _subdivide_ends(x1: float, y1: float, x2: float, y2: float, n: int, grade: float = 1.3):
    half = max(1, n // 2)
    xm, ym = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
    return _subdivide(x1, y1, xm, ym, half, grade) + _subdivide(xm, ym, x2, y2, max(1, n - half), 1.0 / grade)


def _solve_microstrip(segments, mode: str) -> float:
    """Solve Laplace's equation above a ground plane at y=0 with x=0 symmetry ('even' or 'odd')."""
    ps = _prep_segs(segments)
    n = len(ps)
    sign_x = 1.0 if mode == "even" else -1.0
    A = [[0.0] * n for _ in range(n)]
    b = [0.0] * n

    for i, (_, _, _, _, _, _, _, xi, yi, nxi, nyi, kind, v1, v2) in enumerate(ps):
        row = A[i]
        if kind == "cond":
            b[i] = v1
            for j, (x1, y1, x2, y2, length, tx, ty, *_) in enumerate(ps):
                p0 = _pot_ms(xi, yi, x1, y1, length, tx, ty)
                p1 = _pot_ms(xi, yi, x1, -y1, length, tx, -ty)
                p2 = _pot_ms(xi, yi, -x2, y2, length, tx, -ty)
                p3 = _pot_ms(xi, yi, -x2, -y2, length, tx, ty)
                row[j] = (p0 - p1) + sign_x * (p2 - p3)
        else:
            k_er = (v2 - v1) / (v1 + v2)
            for j, (x1, y1, x2, y2, length, tx, ty, *_) in enumerate(ps):
                if j == i:
                    ex0, ey0 = 0.0, 0.0
                else:
                    ex0, ey0 = _field_ms(xi, yi, x1, y1, length, tx, ty)
                ex1, ey1 = _field_ms(xi, yi, x1, -y1, length, tx, -ty)
                ex2, ey2 = _field_ms(xi, yi, -x2, y2, length, tx, -ty)
                ex3, ey3 = _field_ms(xi, yi, -x2, -y2, length, tx, ty)
                ex = (ex0 - ex1) + sign_x * (ex2 - ex3)
                ey = (ey0 - ey1) + sign_x * (ey2 - ey3)
                row[j] = k_er * (ex * nxi + ey * nyi) + (0.5 if j == i else 0.0)

    sigma = _solve_linear(A, b)
    q = sum(s[13] * sigma[j] * s[4] for j, s in enumerate(ps) if s[11] == "cond" and s[12] > 0.5)
    return q * (2.0 if mode == "even" else 1.0)


def _g_strip_smooth(dx: float, y: float, yp: float, d_planes: float) -> float:
    """Two-ground-plane Green's function minus the free-space log singularity."""
    k = math.pi / d_planes
    kx = abs(k * dx)
    if kx > 20.0:
        g_strip = 0.0
    else:
        e = math.exp(-kx)
        num = 1.0 - 2.0 * e * math.cos(k * (y - yp)) + e * e
        den = 1.0 - 2.0 * e * math.cos(k * (y + yp)) + e * e
        if num < 1e-30:
            s = math.sin(k * y)
            return -math.log((k * k) / (4.0 * s * s)) / FOUR_PI
        g_strip = -math.log(num / den) / FOUR_PI
    r2 = dx * dx + (y - yp) * (y - yp)
    return g_strip + 0.5 * math.log(r2) / TWO_PI


def _e_strip_smooth(dx: float, y: float, yp: float, d_planes: float) -> tuple[float, float]:
    k = math.pi / d_planes
    kx = k * dx
    akx = abs(kx)
    if akx > 20.0:
        ex_s, ey_s = 0.0, 0.0
    else:
        e = math.exp(-akx)
        e2 = e * e
        sgn = 1.0 if kx >= 0 else -1.0
        sh = 0.5 * (1.0 - e2) * sgn
        ch = 0.5 * (1.0 + e2)
        dm = ch - e * math.cos(k * (y - yp))
        dp = ch - e * math.cos(k * (y + yp))
        if dm < 1e-26:
            return 0.0, -k / FOUR_PI * (math.cos(k * y) / math.sin(k * y))
        ex_s = (k / FOUR_PI) * (sh / dm - sh / dp)
        ey_s = (k / FOUR_PI) * (e * math.sin(k * (y - yp)) / dm - e * math.sin(k * (y + yp)) / dp)
    r2 = dx * dx + (y - yp) * (y - yp)
    return ex_s - dx / (TWO_PI * r2), ey_s - (y - yp) / (TWO_PI * r2)


def _solve_stripline(segments, d_planes: float, mode: str) -> float:
    """Solve Laplace's equation between ground planes at y=0 and y=d_planes with x=0 symmetry."""
    ps = _prep_segs(segments)
    n = len(ps)
    sign_x = 1.0 if mode == "even" else -1.0
    A = [[0.0] * n for _ in range(n)]
    b = [0.0] * n
    qpts = [[(mx + t * length * tx, my + t * length * ty, 0.5 * length) for t in _GAUSS2]
            for _, _, _, _, length, tx, ty, mx, my, *_ in ps]

    for i, (_, _, _, _, _, _, _, xi, yi, nxi, nyi, kind, v1, v2) in enumerate(ps):
        row = A[i]
        if kind == "cond":
            b[i] = v1
            for j, (x1, y1, x2, y2, length, tx, ty, *_) in enumerate(ps):
                p = _pot_ms(xi, yi, x1, y1, length, tx, ty) + sign_x * _pot_ms(xi, yi, -x2, y2, length, tx, -ty)
                for qx, qy, w in qpts[j]:
                    p += w * (_g_strip_smooth(xi - qx, yi, qy, d_planes)
                              + sign_x * _g_strip_smooth(xi + qx, yi, qy, d_planes))
                row[j] = p
        else:
            k_er = (v2 - v1) / (v1 + v2)
            for j, (x1, y1, x2, y2, length, tx, ty, *_) in enumerate(ps):
                ex, ey = (0.0, 0.0) if j == i else _field_ms(xi, yi, x1, y1, length, tx, ty)
                ex2, ey2 = _field_ms(xi, yi, -x2, y2, length, tx, -ty)
                ex += sign_x * ex2
                ey += sign_x * ey2
                for qx, qy, w in qpts[j]:
                    sx1, sy1 = _e_strip_smooth(xi - qx, yi, qy, d_planes)
                    sx2, sy2 = _e_strip_smooth(xi + qx, yi, qy, d_planes)
                    ex += w * (sx1 + sign_x * sx2)
                    ey += w * (sy1 + sign_x * sy2)
                row[j] = k_er * (ex * nxi + ey * nyi) + (0.5 if j == i else 0.0)

    sigma = _solve_linear(A, b)
    q = sum(s[13] * sigma[j] * s[4] for j, s in enumerate(ps) if s[11] == "cond" and s[12] > 0.5)
    return q * (2.0 if mode == "even" else 1.0)


# --------------------------------------------------------------------------- Polar Si9000 structures

def coated_microstrip_z0(h1: float, er1: float, w1: float, w2: float, t1: float,
                         c1: float, c2: float, c_er: float) -> float:
    """Single-ended coated microstrip (Polar Si9000 CoatedMicrostrip1B)."""
    x_bot, x_top = 0.5 * w1, 0.5 * w2
    x_max = max(7.0 * h1, 5.0 * w1, 1.0)
    segs_er, segs_air = [], []

    def add_cond(pts, er: float) -> None:
        for x1, y1, x2, y2 in pts:
            segs_er.append((x1, y1, x2, y2, "cond", 1.0, er))
            segs_air.append((x1, y1, x2, y2, "cond", 1.0, 1.0))

    add_cond(_subdivide(0.0, h1, x_bot, h1, 5, 1.0 / 1.3), er1)
    add_cond(_subdivide_ends(x_bot, h1, x_top, h1 + t1, 5, 1.3), c_er)
    add_cond(_subdivide(x_top, h1 + t1, 0.0, h1 + t1, 5, 1.3), c_er)

    for x1, y1, x2, y2 in _subdivide(x_bot, h1, x_max, h1, 14, 1.35):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))

    y_top, y_sub = h1 + t1 + c2, h1 + c1
    x_sh_top = x_top + 0.5 * c2
    x_sh_bot = x_bot + c1
    if y_top > y_sub + 1e-6:
        for x1, y1, x2, y2 in _subdivide(0.0, y_top, x_sh_top, y_top, 4, 1.0 / 1.25):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        for x1, y1, x2, y2 in _subdivide_ends(x_sh_top, y_top, x_sh_bot, y_sub, 4, 1.2):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        for x1, y1, x2, y2 in _subdivide(x_sh_bot, y_sub, x_max, y_sub, 12, 1.35):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    else:
        for x1, y1, x2, y2 in _subdivide(0.0, y_sub, x_max, y_sub, 16, 1.32):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))

    return ETA0 / math.sqrt(_solve_microstrip(segs_er, "even") * _solve_microstrip(segs_air, "even"))


def diff_cpwg_coated_zdiff(h1: float, er1: float, w1: float, w2: float, s1: float, d1: float,
                           t1: float, c1: float, c2: float, c3: float, c_er: float,
                           g1: float | None = None) -> float:
    """Edge-coupled differential grounded coplanar waveguide with solder mask
    (Polar Si9000 DiffCoatedCoplanarWaveguideWithLowerGnd1B)."""
    d = 0.5 * (w1 - w2)
    x_ib = 0.5 * s1
    x_ob = x_ib + w1
    x_it = x_ib + d
    x_ot = x_ob - d
    x_gb = x_ob + d1
    x_gt = x_gb + d
    g_width = max(g1 if g1 is not None else 4.0 * h1, 4.0 * h1, 0.5)
    x_ge = x_gb + g_width
    x_max = x_ge + max(3.0 * h1, 0.5)
    segs_er, segs_air = [], []

    def add_cond(pts, v: float, er: float) -> None:
        for x1, y1, x2, y2 in pts:
            segs_er.append((x1, y1, x2, y2, "cond", v, er))
            segs_air.append((x1, y1, x2, y2, "cond", v, 1.0))

    add_cond(_subdivide_ends(x_ib, h1, x_ob, h1, 6, 1.3), 1.0, er1)
    add_cond(_subdivide_ends(x_ob, h1, x_ot, h1 + t1, 5, 1.3), 1.0, c_er)
    add_cond(_subdivide_ends(x_ot, h1 + t1, x_it, h1 + t1, 6, 1.3), 1.0, c_er)
    add_cond(_subdivide_ends(x_it, h1 + t1, x_ib, h1, 5, 1.3), 1.0, c_er)

    add_cond(_subdivide(x_gb, h1, x_ge, h1, 8, 1.4), 0.0, er1)
    add_cond(_subdivide_ends(x_gb, h1, x_gt, h1 + t1, 4, 1.3), 0.0, c_er)
    add_cond(_subdivide(x_gt, h1 + t1, x_ge, h1 + t1, 8, 1.4), 0.0, c_er)
    add_cond(_subdivide(x_ge, h1, x_ge, h1 + t1, 2, 1.0), 0.0, c_er)

    for x1, y1, x2, y2 in _subdivide(0.0, h1, x_ib, h1, 4, 1.0 / 1.3):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))
    for x1, y1, x2, y2 in _subdivide_ends(x_ob, h1, x_gb, h1, 8, 1.3):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))
    for x1, y1, x2, y2 in _subdivide(x_ge, h1, x_max, h1, 5, 1.4):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))

    y_top, y_mid, y_sub = h1 + t1 + c2, h1 + c3, h1 + c1
    dx_c = c2 * 0.85
    if x_ib > c1 + 1e-6:
        for x1, y1, x2, y2 in _subdivide(0.0, y_mid, x_ib - c1, y_mid, 2, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    x_in0 = max(0.0, x_ib - c1)
    x_in1 = max(x_in0 + 1e-5, x_it - dx_c)
    for x1, y1, x2, y2 in _subdivide(x_in0, y_mid, x_in1, y_top, 2, 1.0):
        segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    x_out1 = x_ot + dx_c
    for x1, y1, x2, y2 in _subdivide(x_in1, y_top, x_out1, y_top, 4, 1.0):
        segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))

    if y_top > y_sub + 1e-6 and d1 > 2.0 * c2:
        x1b = min(x_ob + c1, 0.5 * (x_ob + x_gb))
        x2b = max(x_gb - c1, 0.5 * (x_ob + x_gb))
        x2s = x_gt - dx_c
        for x1, y1, x2, y2 in _subdivide(x_out1, y_top, x1b, y_sub, 3, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        if x2b > x1b + 1e-6:
            for x1, y1, x2, y2 in _subdivide(x1b, y_sub, x2b, y_sub, 3, 1.0):
                segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        for x1, y1, x2, y2 in _subdivide(x2b, y_sub, x2s, y_top, 3, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        for x1, y1, x2, y2 in _subdivide(x2s, y_top, x_max, y_top, 9, 1.35):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    else:
        for x1, y1, x2, y2 in _subdivide(x_out1, y_top, x_max, y_top, 14, 1.3):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))

    return 2.0 * ETA0 / math.sqrt(_solve_microstrip(segs_er, "odd") * _solve_microstrip(segs_air, "odd"))


def diff_coated_microstrip_zdiff(h1: float, er1: float, w1: float, w2: float, s1: float,
                                 t1: float, c1: float, c2: float, c3: float, c_er: float) -> float:
    """Edge-coupled differential coated microstrip (Polar Si9000 DiffEdgeCoupledCoatedMicrostrip1B)."""
    d = 0.5 * (w1 - w2)
    x_ib = 0.5 * s1
    x_ob = x_ib + w1
    x_it = x_ib + d
    x_ot = x_ob - d
    x_max = max(x_ob + 7.0 * h1, x_ob + 5.0 * w1, 1.0)
    segs_er, segs_air = [], []

    def add_cond(pts, er: float) -> None:
        for x1, y1, x2, y2 in pts:
            segs_er.append((x1, y1, x2, y2, "cond", 1.0, er))
            segs_air.append((x1, y1, x2, y2, "cond", 1.0, 1.0))

    add_cond(_subdivide_ends(x_ib, h1, x_ob, h1, 6, 1.3), er1)
    add_cond(_subdivide_ends(x_ob, h1, x_ot, h1 + t1, 4, 1.3), c_er)
    add_cond(_subdivide_ends(x_ot, h1 + t1, x_it, h1 + t1, 6, 1.3), c_er)
    add_cond(_subdivide_ends(x_it, h1 + t1, x_ib, h1, 4, 1.3), c_er)

    for x1, y1, x2, y2 in _subdivide(0.0, h1, x_ib, h1, 4, 1.0 / 1.3):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))
    for x1, y1, x2, y2 in _subdivide(x_ob, h1, x_max, h1, 12, 1.38):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))

    y_top, y_mid, y_sub = h1 + t1 + c2, h1 + c3, h1 + c1
    dx_c = c2 * 0.85
    if x_ib > c1 + 1e-6:
        for x1, y1, x2, y2 in _subdivide(0.0, y_mid, x_ib - c1, y_mid, 2, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    x_in0 = max(0.0, x_ib - c1)
    x_in1 = max(x_in0 + 1e-5, x_it - dx_c)
    for x1, y1, x2, y2 in _subdivide(x_in0, y_mid, x_in1, y_top, 2, 1.0):
        segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    x_out1 = x_ot + dx_c
    for x1, y1, x2, y2 in _subdivide(x_in1, y_top, x_out1, y_top, 4, 1.0):
        segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    x_out0 = x_ob + c1
    for x1, y1, x2, y2 in _subdivide(x_out1, y_top, x_out0, y_sub, 3, 1.0):
        segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    for x1, y1, x2, y2 in _subdivide(x_out0, y_sub, x_max, y_sub, 10, 1.38):
        segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))

    return 2.0 * ETA0 / math.sqrt(_solve_microstrip(segs_er, "odd") * _solve_microstrip(segs_air, "odd"))


def cpwg_coated_z0(h1: float, er1: float, w1: float, w2: float, d1: float,
                   t1: float, c1: float, c2: float, c_er: float, g1: float | None = None) -> float:
    """Grounded coplanar waveguide with solder mask (Polar Si9000 CoatedCoplanarWaveguideWithLowerGnd1B)."""
    x_bot, x_top = 0.5 * w1, 0.5 * w2
    d = 0.5 * (w1 - w2)
    x_gb = x_bot + d1
    x_gt = x_gb + d
    g_width = max(g1 if g1 is not None else 4.0 * h1, 4.0 * h1, 0.5)
    x_ge = x_gb + g_width
    x_max = x_ge + max(3.0 * h1, 0.5)
    segs_er, segs_air = [], []

    def add_cond(pts, v: float, er: float) -> None:
        for x1, y1, x2, y2 in pts:
            segs_er.append((x1, y1, x2, y2, "cond", v, er))
            segs_air.append((x1, y1, x2, y2, "cond", v, 1.0))

    add_cond(_subdivide(0.0, h1, x_bot, h1, 6, 1.0 / 1.3), 1.0, er1)
    add_cond(_subdivide_ends(x_bot, h1, x_top, h1 + t1, 6, 1.3), 1.0, c_er)
    add_cond(_subdivide(x_top, h1 + t1, 0.0, h1 + t1, 6, 1.3), 1.0, c_er)

    add_cond(_subdivide(x_gb, h1, x_ge, h1, 9, 1.4), 0.0, er1)
    add_cond(_subdivide_ends(x_gb, h1, x_gt, h1 + t1, 5, 1.3), 0.0, c_er)
    add_cond(_subdivide(x_gt, h1 + t1, x_ge, h1 + t1, 9, 1.4), 0.0, c_er)
    add_cond(_subdivide(x_ge, h1, x_ge, h1 + t1, 2, 1.0), 0.0, c_er)

    for x1, y1, x2, y2 in _subdivide_ends(x_bot, h1, x_gb, h1, 8, 1.3):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))
    for x1, y1, x2, y2 in _subdivide(x_ge, h1, x_max, h1, 6, 1.4):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))

    y_top, y_sub = h1 + t1 + c2, h1 + c1
    if y_top > y_sub + 1e-6 and d1 > 2.0 * c2:
        x1s = x_top + 0.5 * c2
        x1b = min(x_bot + c1, 0.5 * (x_bot + x_gb))
        x2b = max(x_gb - c1, 0.5 * (x_bot + x_gb))
        x2s = x_gt - 0.5 * c2
        for x1, y1, x2, y2 in _subdivide(0.0, y_top, x1s, y_top, 5, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        for x1, y1, x2, y2 in _subdivide(x1s, y_top, x1b, y_sub, 3, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        if x2b > x1b + 1e-6:
            for x1, y1, x2, y2 in _subdivide(x1b, y_sub, x2b, y_sub, 4, 1.0):
                segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        for x1, y1, x2, y2 in _subdivide(x2b, y_sub, x2s, y_top, 3, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        for x1, y1, x2, y2 in _subdivide(x2s, y_top, x_max, y_top, 10, 1.35):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    else:
        for x1, y1, x2, y2 in _subdivide(0.0, y_top, x_max, y_top, 18, 1.3):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))

    return ETA0 / math.sqrt(_solve_microstrip(segs_er, "even") * _solve_microstrip(segs_air, "even"))


def diff_cpwg_coated_zdiff(h1: float, er1: float, w1: float, w2: float, s1: float, d1: float,
                           t1: float, c1: float, c2: float, c3: float, c_er: float,
                           g1: float | None = None) -> float:
    """Edge-coupled differential grounded coplanar waveguide with solder mask
    (Polar Si9000 DiffCoatedCoplanarWaveguideWithLowerGnd1B)."""
    d = 0.5 * (w1 - w2)
    x_ib = 0.5 * s1
    x_ob = x_ib + w1
    x_it = x_ib + d
    x_ot = x_ob - d
    x_gb = x_ob + d1
    x_gt = x_gb + d
    g_width = max(g1 if g1 is not None else 4.0 * h1, 4.0 * h1, 0.5)
    x_ge = x_gb + g_width
    x_max = x_ge + max(3.0 * h1, 0.5)
    segs_er, segs_air = [], []

    def add_cond(pts, v: float, er: float) -> None:
        for x1, y1, x2, y2 in pts:
            segs_er.append((x1, y1, x2, y2, "cond", v, er))
            segs_air.append((x1, y1, x2, y2, "cond", v, 1.0))

    add_cond(_subdivide_ends(x_ib, h1, x_ob, h1, 6, 1.3), 1.0, er1)
    add_cond(_subdivide_ends(x_ob, h1, x_ot, h1 + t1, 5, 1.3), 1.0, c_er)
    add_cond(_subdivide_ends(x_ot, h1 + t1, x_it, h1 + t1, 6, 1.3), 1.0, c_er)
    add_cond(_subdivide_ends(x_it, h1 + t1, x_ib, h1, 5, 1.3), 1.0, c_er)

    add_cond(_subdivide(x_gb, h1, x_ge, h1, 8, 1.4), 0.0, er1)
    add_cond(_subdivide_ends(x_gb, h1, x_gt, h1 + t1, 4, 1.3), 0.0, c_er)
    add_cond(_subdivide(x_gt, h1 + t1, x_ge, h1 + t1, 8, 1.4), 0.0, c_er)
    add_cond(_subdivide(x_ge, h1, x_ge, h1 + t1, 2, 1.0), 0.0, c_er)

    for x1, y1, x2, y2 in _subdivide(0.0, h1, x_ib, h1, 4, 1.0 / 1.3):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))
    for x1, y1, x2, y2 in _subdivide_ends(x_ob, h1, x_gb, h1, 8, 1.3):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))
    for x1, y1, x2, y2 in _subdivide(x_ge, h1, x_max, h1, 5, 1.4):
        segs_er.append((x1, y1, x2, y2, "diel", er1, c_er))

    y_top, y_mid, y_sub = h1 + t1 + c2, h1 + c3, h1 + c1
    dx_c = c2 * 0.85
    if x_ib > c1 + 1e-6:
        for x1, y1, x2, y2 in _subdivide(0.0, y_mid, x_ib - c1, y_mid, 2, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    x_in0 = max(0.0, x_ib - c1)
    x_in1 = max(x_in0 + 1e-5, x_it - dx_c)
    for x1, y1, x2, y2 in _subdivide(x_in0, y_mid, x_in1, y_top, 2, 1.0):
        segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    x_out1 = x_ot + dx_c
    for x1, y1, x2, y2 in _subdivide(x_in1, y_top, x_out1, y_top, 4, 1.0):
        segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))

    if y_top > y_sub + 1e-6 and d1 > 2.0 * c2:
        x1b = min(x_ob + c1, 0.5 * (x_ob + x_gb))
        x2b = max(x_gb - c1, 0.5 * (x_ob + x_gb))
        x2s = x_gt - dx_c
        for x1, y1, x2, y2 in _subdivide(x_out1, y_top, x1b, y_sub, 3, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        if x2b > x1b + 1e-6:
            for x1, y1, x2, y2 in _subdivide(x1b, y_sub, x2b, y_sub, 3, 1.0):
                segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        for x1, y1, x2, y2 in _subdivide(x2b, y_sub, x2s, y_top, 3, 1.0):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
        for x1, y1, x2, y2 in _subdivide(x2s, y_top, x_max, y_top, 9, 1.35):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))
    else:
        for x1, y1, x2, y2 in _subdivide(x_out1, y_top, x_max, y_top, 14, 1.3):
            segs_er.append((x1, y1, x2, y2, "diel", c_er, 1.0))

    return 2.0 * ETA0 / math.sqrt(_solve_microstrip(segs_er, "odd") * _solve_microstrip(segs_air, "odd"))


def offset_stripline_z0(h1: float, er1: float, h2: float, er2: float,
                        w1: float, w2: float, t1: float) -> float:
    """Single-ended offset stripline (Polar Si9000 OffsetStripline1B1A)."""
    d_planes = h1 + h2
    x_bot, x_top = 0.5 * w1, 0.5 * w2
    x_max = max(5.0 * d_planes, 4.0 * w1, 1.0)
    segs_er, segs_air = [], []

    def add_cond(pts, er: float) -> None:
        for x1, y1, x2, y2 in pts:
            segs_er.append((x1, y1, x2, y2, "cond", 1.0, er))
            segs_air.append((x1, y1, x2, y2, "cond", 1.0, 1.0))

    add_cond(_subdivide(0.0, h1, x_bot, h1, 5, 1.0 / 1.3), er1)
    add_cond(_subdivide_ends(x_bot, h1, x_top, h1 + t1, 5, 1.3), er2)
    add_cond(_subdivide(x_top, h1 + t1, 0.0, h1 + t1, 5, 1.3), er2)

    if abs(er1 - er2) > 1e-6:
        for x1, y1, x2, y2 in _subdivide(x_bot, h1, x_max, h1, 12, 1.35):
            segs_er.append((x1, y1, x2, y2, "diel", er1, er2))

    return ETA0 / math.sqrt(_solve_stripline(segs_er, d_planes, "even") * _solve_stripline(segs_air, d_planes, "even"))


def diff_offset_stripline_zdiff(h1: float, er1: float, h2: float, er2: float,
                                w1: float, w2: float, s1: float, t1: float) -> float:
    """Edge-coupled differential offset stripline (Polar Si9000 DiffOffsetStripline1B1A)."""
    d_planes = h1 + h2
    d = 0.5 * (w1 - w2)
    x_ib = 0.5 * s1
    x_ob = x_ib + w1
    x_it = x_ib + d
    x_ot = x_ob - d
    x_max = max(x_ob + 5.0 * d_planes, x_ob + 4.0 * w1, 1.0)
    segs_er, segs_air = [], []

    def add_cond(pts, er: float) -> None:
        for x1, y1, x2, y2 in pts:
            segs_er.append((x1, y1, x2, y2, "cond", 1.0, er))
            segs_air.append((x1, y1, x2, y2, "cond", 1.0, 1.0))

    add_cond(_subdivide_ends(x_ib, h1, x_ob, h1, 6, 1.3), er1)
    add_cond(_subdivide_ends(x_ob, h1, x_ot, h1 + t1, 4, 1.3), er2)
    add_cond(_subdivide_ends(x_ot, h1 + t1, x_it, h1 + t1, 6, 1.3), er2)
    add_cond(_subdivide_ends(x_it, h1 + t1, x_ib, h1, 4, 1.3), er2)

    if abs(er1 - er2) > 1e-6:
        for x1, y1, x2, y2 in _subdivide(0.0, h1, x_ib, h1, 4, 1.0 / 1.3):
            segs_er.append((x1, y1, x2, y2, "diel", er1, er2))
        for x1, y1, x2, y2 in _subdivide(x_ob, h1, x_max, h1, 10, 1.35):
            segs_er.append((x1, y1, x2, y2, "diel", er1, er2))

    return 2.0 * ETA0 / math.sqrt(_solve_stripline(segs_er, d_planes, "odd") * _solve_stripline(segs_air, d_planes, "odd"))


# --------------------------------------------------------------------------- inverse solver

def solve_width(z_of_w: Callable[[float], float], target_z: float,
                w_min: float, w_max: float, tol_ohms: float = 0.03) -> float | None:
    """Solve ``z_of_w(w) == target_z`` (decreasing in w) in log-width space."""
    zlo = z_of_w(w_min)
    if zlo < target_z:
        return None
    zhi = z_of_w(w_max)
    if zhi > target_z:
        return None
    x0, y0 = math.log(w_min), zlo - target_z
    x1, y1 = math.log(w_max), zhi - target_z
    for _ in range(18):
        if abs(y1) <= tol_ohms or abs(x1 - x0) < 2e-4:
            return math.exp(x1)
        if abs(y1 - y0) > 1e-12:
            xm = x0 - y0 * (x1 - x0) / (y1 - y0)
        else:
            xm = 0.5 * (x0 + x1)
        b_lo, b_hi = (x0, x1) if x0 < x1 else (x1, x0)
        if not (b_lo + 0.05 * (b_hi - b_lo) <= xm <= b_hi - 0.05 * (b_hi - b_lo)):
            xm = 0.5 * (b_lo + b_hi)
        ym = z_of_w(math.exp(xm)) - target_z
        if abs(ym) <= tol_ohms:
            return math.exp(xm)
        if (y0 > 0) == (ym > 0):
            x0, y0 = xm, ym
        else:
            x1, y1 = xm, ym
    return math.exp(0.5 * (x0 + x1))


# --------------------------------------------------------------------------- stackup helpers

def _mean_er(d: Data, s: Stackup, start_idx: int, end_idx: int) -> float:
    """Mean dielectric constant across plies between two copper layers (matches JLC's web calculator)."""
    ers = [d.material(mat, s.layers)["epsilon_r"]
           for k in range(start_idx, end_idx)
           for mat, _ in s.dielectrics[k].plies]
    return round(sum(ers) / len(ers), 2)


def _copper_key(oz: float) -> str:
    return f"{oz:g}"


def outer_geometry(d: Data, s: Stackup, side: str = "top") -> OuterGeometry:
    """Outer-layer cross-section (top = L1 ref L2, bottom = Ln ref L(n-1))."""
    imp = d.stack_cfg["impedance"]
    key = _copper_key(s.outer_oz)
    if key not in imp["outer"]:
        raise ValueError(f"{s.id}: no [impedance.outer.{key!r}] parameters in fabs/{d.fab}/stackups.toml")
    o = imp["outer"][key]
    idx = 0 if side == "top" else len(s.dielectrics) - 1
    return OuterGeometry(
        h1=s.dielectrics[idx].thickness,
        er1=_mean_er(d, s, idx, idx + 1),
        t1=float(o["trace_thickness"]),
        etch_delta=float(o["etch_delta"]),
        c1=float(o["mask_substrate"]),
        c2=float(o["mask_trace"]),
        c3=float(o["mask_gap"]),
        c_er=float(d.caps["soldermask"]["epsilon_r"]),
    )


def stripline_geometry(d: Data, s: Stackup, layer: int, up_ref: int, down_ref: int) -> StriplineGeometry:
    """Inner-layer stripline cross-section (1-indexed layer numbers, up_ref < layer < down_ref)."""
    if not (1 <= up_ref < layer < down_ref <= s.layers):
        raise ValueError(f"need 1 <= up_ref < layer < down_ref <= {s.layers}, got {up_ref}, {layer}, {down_ref}")
    imp = d.stack_cfg["impedance"]
    key = _copper_key(s.inner_oz)
    if key not in imp["inner"]:
        raise ValueError(f"{s.id}: no [impedance.inner.{key!r}] parameters in fabs/{d.fab}/stackups.toml")
    inn = imp["inner"][key]
    # Sum dielectrics + any intervening copper layers between signal and each reference plane
    h_down = sum(s.dielectrics[k].thickness for k in range(layer - 1, down_ref - 1))
    h_down += sum(s.copper[k] for k in range(layer, down_ref - 1))
    h_up = sum(s.dielectrics[k].thickness for k in range(up_ref - 1, layer - 1))
    h_up += sum(s.copper[k] for k in range(up_ref, layer - 1))
    er_down = _mean_er(d, s, layer - 1, down_ref - 1)
    er_up = _mean_er(d, s, up_ref - 1, layer - 1)
    # Put the thinner dielectric below (H1) to match Polar's convention.
    if h_down <= h_up:
        h1, er1, h2, er2 = h_down, er_down, h_up, er_up
    else:
        h1, er1, h2, er2 = h_up, er_up, h_down, er_down
    return StriplineGeometry(
        h1=h1, er1=er1, h2=h2, er2=er2,
        t1=float(inn["trace_thickness"]),
        etch_delta=float(inn["etch_delta"]),
    )


# --------------------------------------------------------------------------- netclass presets

def _round_up_05(x: float) -> float:
    return round(math.ceil(x * 20.0 - 1e-9) / 20.0, 2)


def presets_for(d: Data, s: Stackup, min_track_width: float) -> list[ImpedancePreset]:
    """Calculate the fab's standard outer-layer (L1 ref L2) impedance netclass presets.

    Returns only presets that can be routed at or above ``min_track_width`` with
    practical spacing. Results are cached by (outer geometry, min_track_width).
    """
    imp = d.stack_cfg.get("impedance")
    if not imp or not imp.get("preset"):
        return []
    g = outer_geometry(d, s, side="top")
    specs = tuple((p["name"], p["kind"], float(p["ohms"]), p.get("description", "")) for p in imp["preset"])
    key = (g, float(min_track_width), specs)
    cached = _PRESET_CACHE.get(key)
    if cached is not None:
        return list(cached)

    tw = float(min_track_width)
    # Non-coplanar keepout: ~3H keeps coplanar shift < ~1%, clamped to [max(0.20, tw), 1.0].
    cl_ms = max(0.20, tw, min(_round_up_05(3.0 * g.h1), 1.0))
    cl_cpwg = max(0.20, tw)
    w_lo = max(g.etch_delta + 0.01, 0.03)
    w_hi = max(8.0 * g.h1, 5.0)
    s_start = 0.15 if tw <= 0.10 else 0.20
    s_max = min(max(4.0 * g.h1, 0.45), 1.0)
    s_candidates = [round(s_start + 0.05 * k, 2) for k in range(20) if s_start + 0.05 * k <= s_max + 1e-9]
    w_comfy = max(tw, 0.12)

    out: list[ImpedancePreset] = []
    for name, kind, ohms, desc in specs:
        if kind == "SE":
            fn = lambda x: coated_microstrip_z0(g.h1, g.er1, x, x - g.etch_delta, g.t1, g.c1, g.c2, g.c_er)
            w = solve_width(fn, ohms, w_lo, w_hi)
            if w is not None and round(w, 3) >= tw:
                wr = round(w, 3)
                out.append(ImpedancePreset(name, kind, ohms, wr, cl_ms, None, 0.25, round(fn(wr), 2), desc))
        elif kind == "CPWG":
            fn = lambda x: cpwg_coated_z0(g.h1, g.er1, x, x - g.etch_delta, cl_cpwg, g.t1, g.c1, g.c2, g.c_er)
            w = solve_width(fn, ohms, w_lo, w_hi)
            if w is not None and round(w, 3) >= tw:
                wr = round(w, 3)
                out.append(ImpedancePreset(name, kind, ohms, wr, cl_cpwg, None, 0.25, round(fn(wr), 2), desc))
        elif kind in ("DIFF", "DIFF_CPWG"):
            chosen: ImpedancePreset | None = None
            fallback: ImpedancePreset | None = None
            cl = cl_cpwg if kind == "DIFF_CPWG" else cl_ms
            for gap in s_candidates:
                if kind == "DIFF_CPWG":
                    fn = lambda x, s1=gap: diff_cpwg_coated_zdiff(
                        g.h1, g.er1, x, x - g.etch_delta, s1, cl_cpwg, g.t1, g.c1, g.c2, g.c3, g.c_er)
                else:
                    fn = lambda x, s1=gap: diff_coated_microstrip_zdiff(
                        g.h1, g.er1, x, x - g.etch_delta, s1, g.t1, g.c1, g.c2, g.c3, g.c_er)
                w = solve_width(fn, ohms, w_lo, w_hi)
                if w is None:
                    continue
                wr = round(w, 3)
                if wr >= w_comfy:
                    chosen = ImpedancePreset(name, kind, ohms, wr, cl, gap, 0.25, round(fn(wr), 2), desc)
                    break
                if wr >= tw and fallback is None:
                    fallback = ImpedancePreset(name, kind, ohms, wr, cl, gap, 0.25, round(fn(wr), 2), desc)
            if chosen or fallback:
                out.append(chosen or fallback)
        else:
            raise ValueError(f"unknown impedance preset kind {kind!r} for {name!r}")

    _PRESET_CACHE[key] = tuple(out)
    return out
