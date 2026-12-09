from __future__ import annotations

import math

from budline.numeric import bisect, expand_bracket
from budline.units import station_pressure_kpa

MAGNUS_A = 17.625
MAGNUS_B = 243.04
PSYCHROMETER_COEF = 0.000662
ICE_PSYCHROMETER_COEF = 0.000583
SEA_LEVEL_KPA = 101.325


def saturation_vapor_pressure(temp_c: float, over_ice: bool = False) -> float:
    if over_ice and temp_c < 0.0:
        return 0.61115 * math.exp((23.036 - temp_c / 333.7) * (temp_c / (279.82 + temp_c)))
    return 0.61121 * math.exp((18.678 - temp_c / 234.5) * (temp_c / (257.14 + temp_c)))


def actual_vapor_pressure(temp_c: float, rh_pct: float) -> float:
    _check_rh(rh_pct)
    return saturation_vapor_pressure(temp_c) * min(rh_pct, 100.0) / 100.0


def dew_point(temp_c: float, rh_pct: float) -> float:
    _check_rh(rh_pct)
    if rh_pct <= 0.0:
        raise ValueError("dew point undefined at zero humidity")
    gamma = math.log(min(rh_pct, 100.0) / 100.0) + MAGNUS_A * temp_c / (MAGNUS_B + temp_c)
    return MAGNUS_B * gamma / (MAGNUS_A - gamma)


def frost_point(temp_c: float, rh_pct: float) -> float:
    td = dew_point(temp_c, rh_pct)
    if td >= 0.0:
        return td
    e = actual_vapor_pressure(temp_c, rh_pct)
    if saturation_vapor_pressure(min(temp_c, 0.0), over_ice=True) <= e:
        return min(temp_c, 0.0)
    return bisect(lambda t: saturation_vapor_pressure(t, over_ice=True) - e, -80.0, temp_c, tol=1e-5)


def relative_humidity(temp_c: float, dew_point_c: float) -> float:
    _check_order(temp_c, dew_point_c)
    rh = 100.0 * saturation_vapor_pressure(dew_point_c) / saturation_vapor_pressure(temp_c)
    return min(rh, 100.0)


def _wet_bulb_residual(temp_c: float, e_actual: float, pressure_kpa: float):
    def residual(tw: float) -> float:
        ice = tw < 0.0
        coef = ICE_PSYCHROMETER_COEF if ice else PSYCHROMETER_COEF
        return saturation_vapor_pressure(tw, over_ice=ice) - coef * pressure_kpa * (temp_c - tw) - e_actual

    return residual


def wet_bulb(
    temp_c: float,
    dew_point_c: float,
    pressure_kpa: float = SEA_LEVEL_KPA,
    tolerance: float = 1e-4,
) -> float:
    _check_order(temp_c, dew_point_c)
    residual = _wet_bulb_residual(temp_c, saturation_vapor_pressure(dew_point_c), pressure_kpa)
    if residual(temp_c) <= 0:
        return temp_c
    lo, hi = expand_bracket(residual, dew_point_c - 1.0, temp_c, step=5.0, limit=-90.0)
    return bisect(residual, lo, hi, tol=tolerance / 2)


def wet_bulb_at_elevation(temp_c: float, dew_point_c: float, elevation_m: float) -> float:
    return wet_bulb(temp_c, dew_point_c, station_pressure_kpa(elevation_m))


def air_temp_for_wet_bulb(
    target_wet_bulb_c: float,
    dew_point_c: float,
    pressure_kpa: float = SEA_LEVEL_KPA,
) -> float:
    """Air temperature at which the wet bulb would sit at target for a fixed dew point."""
    if dew_point_c >= target_wet_bulb_c:
        return target_wet_bulb_c

    def gap(air: float) -> float:
        return wet_bulb(air, dew_point_c, pressure_kpa) - target_wet_bulb_c

    lo, hi = expand_bracket(gap, target_wet_bulb_c, target_wet_bulb_c + 40.0, step=20.0, limit=120.0, grow="hi")
    return bisect(gap, lo, hi, tol=1e-5)


def evaporative_cooling_depth(temp_c: float, dew_point_c: float, pressure_kpa: float = SEA_LEVEL_KPA) -> float:
    return temp_c - wet_bulb(temp_c, dew_point_c, pressure_kpa)


def _check_rh(rh_pct: float) -> None:
    if math.isnan(rh_pct) or rh_pct < 0.0 or rh_pct > 105.0:
        raise ValueError(f"relative humidity out of range: {rh_pct}")


def _check_order(temp_c: float, dew_point_c: float) -> None:
    if dew_point_c > temp_c + 1e-9:
        raise ValueError("dew point above air temperature")
