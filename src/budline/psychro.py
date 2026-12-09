from __future__ import annotations

import math

from budline.units import station_pressure_kpa

MAGNUS_A = 17.625
MAGNUS_B = 243.04
PSYCHROMETER_COEF = 0.000662
ICE_PSYCHROMETER_COEF = 0.000583


def saturation_vapor_pressure(temp_c: float, over_ice: bool = False) -> float:
    if over_ice and temp_c < 0.0:
        return 0.61115 * math.exp((23.036 - temp_c / 333.7) * (temp_c / (279.82 + temp_c)))
    return 0.61121 * math.exp((18.678 - temp_c / 234.5) * (temp_c / (257.14 + temp_c)))


def actual_vapor_pressure(temp_c: float, rh_pct: float) -> float:
    _check_rh(rh_pct)
    return saturation_vapor_pressure(temp_c) * rh_pct / 100.0


def dew_point(temp_c: float, rh_pct: float) -> float:
    _check_rh(rh_pct)
    if rh_pct <= 0.0:
        raise ValueError("dew point undefined at zero humidity")
    gamma = math.log(rh_pct / 100.0) + MAGNUS_A * temp_c / (MAGNUS_B + temp_c)
    return MAGNUS_B * gamma / (MAGNUS_A - gamma)


def frost_point(temp_c: float, rh_pct: float) -> float:
    e = actual_vapor_pressure(temp_c, rh_pct)
    lo, hi = -80.0, temp_c
    if saturation_vapor_pressure(hi, over_ice=True) <= e:
        return dew_point(temp_c, rh_pct)
    for _ in range(80):
        mid = (lo + hi) / 2.0
        if saturation_vapor_pressure(mid, over_ice=True) > e:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2.0


def relative_humidity(temp_c: float, dew_point_c: float) -> float:
    if dew_point_c > temp_c + 1e-9:
        raise ValueError("dew point above air temperature")
    rh = 100.0 * saturation_vapor_pressure(dew_point_c) / saturation_vapor_pressure(temp_c)
    return min(rh, 100.0)


def wet_bulb(
    temp_c: float,
    dew_point_c: float,
    pressure_kpa: float = 101.325,
    tolerance: float = 1e-4,
) -> float:
    if dew_point_c > temp_c + 1e-9:
        raise ValueError("dew point above air temperature")
    e_actual = saturation_vapor_pressure(dew_point_c)

    def residual(tw: float) -> float:
        coef = ICE_PSYCHROMETER_COEF if tw < 0.0 else PSYCHROMETER_COEF
        es = saturation_vapor_pressure(tw, over_ice=tw < 0.0)
        return es - coef * pressure_kpa * (temp_c - tw) - e_actual

    lo, hi = dew_point_c - 1.0, temp_c
    if residual(hi) <= 0:
        return temp_c
    while residual(lo) > 0:
        lo -= 5.0
        if lo < -90:
            raise ArithmeticError("wet bulb search diverged")
    while hi - lo > tolerance:
        mid = (lo + hi) / 2.0
        if residual(mid) > 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2.0


def wet_bulb_at_elevation(temp_c: float, dew_point_c: float, elevation_m: float) -> float:
    return wet_bulb(temp_c, dew_point_c, station_pressure_kpa(elevation_m))


def air_temp_for_wet_bulb(
    target_wet_bulb_c: float,
    dew_point_c: float,
    pressure_kpa: float = 101.325,
) -> float:
    """Air temperature at which the wet bulb would sit at target for a fixed dew point."""
    if dew_point_c >= target_wet_bulb_c:
        return target_wet_bulb_c
    lo, hi = target_wet_bulb_c, target_wet_bulb_c + 40.0
    while wet_bulb(hi, dew_point_c, pressure_kpa) < target_wet_bulb_c:
        hi += 20.0
        if hi > 120:
            raise ArithmeticError("no air temperature reaches that wet bulb")
    for _ in range(60):
        mid = (lo + hi) / 2.0
        if wet_bulb(mid, dew_point_c, pressure_kpa) < target_wet_bulb_c:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def evaporative_cooling_depth(temp_c: float, dew_point_c: float, pressure_kpa: float = 101.325) -> float:
    return temp_c - wet_bulb(temp_c, dew_point_c, pressure_kpa)


def _check_rh(rh_pct: float) -> None:
    if math.isnan(rh_pct) or rh_pct < 0.0 or rh_pct > 100.5:
        raise ValueError(f"relative humidity out of range: {rh_pct}")
