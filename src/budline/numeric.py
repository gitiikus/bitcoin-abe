from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass


class NoBracket(ArithmeticError):
    pass


def bisect(
    fn: Callable[[float], float],
    lo: float,
    hi: float,
    tol: float = 1e-6,
    max_iter: int = 200,
) -> float:
    f_lo = fn(lo)
    f_hi = fn(hi)
    if f_lo == 0:
        return lo
    if f_hi == 0:
        return hi
    if (f_lo > 0) == (f_hi > 0):
        raise NoBracket(f"root not bracketed in [{lo}, {hi}]")
    for _ in range(max_iter):
        mid = (lo + hi) / 2.0
        f_mid = fn(mid)
        if f_mid == 0 or (hi - lo) / 2.0 < tol:
            return mid
        if (f_mid > 0) == (f_lo > 0):
            lo, f_lo = mid, f_mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def expand_bracket(
    fn: Callable[[float], float],
    lo: float,
    hi: float,
    step: float,
    limit: float,
    grow: str = "lo",
) -> tuple[float, float]:
    """Push one edge outward until fn changes sign, or give up at limit."""
    f_fixed = fn(hi if grow == "lo" else lo)
    while True:
        edge = lo if grow == "lo" else hi
        if (fn(edge) > 0) != (f_fixed > 0):
            return lo, hi
        if grow == "lo":
            lo -= step
            if lo < limit:
                raise NoBracket("bracket expansion hit limit")
        else:
            hi += step
            if hi > limit:
                raise NoBracket("bracket expansion hit limit")


def linear_interp(x: float, xs: Sequence[float], ys: Sequence[float]) -> float:
    if len(xs) != len(ys) or not xs:
        raise ValueError("xs and ys must be the same non-zero length")
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for i in range(1, len(xs)):
        if x <= xs[i]:
            x0, x1 = xs[i - 1], xs[i]
            y0, y1 = ys[i - 1], ys[i]
            if x1 == x0:
                return y1
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return ys[-1]


@dataclass(frozen=True, slots=True)
class LinearFit:
    slope: float
    intercept: float
    r2: float
    n: int
    residual_sd: float

    def predict(self, x: float) -> float:
        return self.slope * x + self.intercept


def least_squares(xs: Sequence[float], ys: Sequence[float]) -> LinearFit:
    n = len(xs)
    if n != len(ys) or n < 2:
        raise ValueError("need at least two paired points")
    mx = math.fsum(xs) / n
    my = math.fsum(ys) / n
    sxx = math.fsum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        raise ValueError("x values are all identical")
    sxy = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = math.fsum((y - my) ** 2 for y in ys)
    ss_res = math.fsum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys, strict=True))
    r2 = 1.0 - ss_res / ss_tot if ss_tot else 1.0
    sd = math.sqrt(ss_res / (n - 2)) if n > 2 else 0.0
    return LinearFit(slope, intercept, r2, n, sd)


def solve_linear(matrix: Sequence[Sequence[float]], rhs: Sequence[float]) -> list[float]:
    """Gaussian elimination with partial pivoting. Small systems only."""
    n = len(matrix)
    if any(len(row) != n for row in matrix) or len(rhs) != n:
        raise ValueError("matrix must be square and match rhs")
    a = [list(map(float, row)) + [float(b)] for row, b in zip(matrix, rhs, strict=True)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            raise ValueError("matrix is singular")
        a[col], a[pivot] = a[pivot], a[col]
        for r in range(col + 1, n):
            factor = a[r][col] / a[col][col]
            for c in range(col, n + 1):
                a[r][c] -= factor * a[col][c]
    out = [0.0] * n
    for r in range(n - 1, -1, -1):
        out[r] = (a[r][n] - math.fsum(a[r][c] * out[c] for c in range(r + 1, n))) / a[r][r]
    return out


def multiple_regression(rows: Sequence[Sequence[float]], ys: Sequence[float]) -> tuple[list[float], float]:
    """Ordinary least squares with an intercept. Returns ([intercept, b1..bk], residual sd)."""
    if len(rows) != len(ys):
        raise ValueError("rows and ys differ in length")
    k = len(rows[0]) + 1 if rows else 0
    if len(rows) <= k:
        raise ValueError(f"need more than {k} observations")
    design = [[1.0, *r] for r in rows]
    xtx = [[math.fsum(d[i] * d[j] for d in design) for j in range(k)] for i in range(k)]
    xty = [math.fsum(d[i] * y for d, y in zip(design, ys, strict=True)) for i in range(k)]
    coef = solve_linear(xtx, xty)
    resid = [y - math.fsum(c * v for c, v in zip(coef, d, strict=True)) for d, y in zip(design, ys, strict=True)]
    sd = math.sqrt(math.fsum(e * e for e in resid) / (len(ys) - k))
    return coef, sd


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))
