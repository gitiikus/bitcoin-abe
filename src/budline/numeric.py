from __future__ import annotations

import math
from collections.abc import Callable, Sequence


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


def least_squares(xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float, float]:
    """Slope, intercept and r squared for a straight line fit."""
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
    return slope, intercept, r2


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))
