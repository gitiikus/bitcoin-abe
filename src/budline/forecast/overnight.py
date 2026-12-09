from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from budline.numeric import least_squares, multiple_regression
from budline.stations.readings import Reading

Z90 = 1.645


@dataclass(frozen=True, slots=True)
class NightRecord:
    evening: date
    sunset_temp_c: float
    sunset_dew_point_c: float
    observed_min_c: float


@dataclass(frozen=True, slots=True)
class SiteFormula:
    intercept: float
    temp_coef: float
    dew_coef: float
    residual_sd: float
    nights: int

    def predict(self, sunset_temp_c: float, sunset_dew_point_c: float) -> float:
        return self.intercept + self.temp_coef * sunset_temp_c + self.dew_coef * sunset_dew_point_c


@dataclass(frozen=True, slots=True)
class Projection:
    method: str
    min_c: float
    sd_c: float
    notes: tuple[str, ...] = ()

    @property
    def pessimistic_c(self) -> float:
        return self.min_c - Z90 * self.sd_c


@dataclass
class OvernightForecast:
    sunset: datetime
    sunrise: datetime
    projections: list[Projection] = field(default_factory=list)

    @property
    def best(self) -> Projection | None:
        if not self.projections:
            return None
        if len(self.projections) == 1:
            return self.projections[0]
        weights = [1.0 / max(p.sd_c, 0.15) ** 2 for p in self.projections]
        total = sum(weights)
        mean = sum(w * p.min_c for w, p in zip(weights, self.projections, strict=True)) / total
        sd = math.sqrt(1.0 / total)
        notes = tuple(n for p in self.projections for n in p.notes)
        return Projection("blend", mean, sd, notes)


MIN_CALIBRATION_NIGHTS = 6


def calibrate_site(history: Sequence[NightRecord]) -> SiteFormula:
    if len(history) < MIN_CALIBRATION_NIGHTS:
        raise ValueError(f"need at least {MIN_CALIBRATION_NIGHTS} calibration nights, got {len(history)}")
    rows = [(n.sunset_temp_c, n.sunset_dew_point_c) for n in history]
    ys = [n.observed_min_c for n in history]
    (a, b, c), sd = multiple_regression(rows, ys)
    return SiteFormula(a, b, c, sd, len(history))


def site_projection(formula: SiteFormula, sunset_temp_c: float, sunset_dew_point_c: float) -> Projection:
    predicted = formula.predict(sunset_temp_c, sunset_dew_point_c)
    notes = []
    if formula.nights < 15:
        notes.append(f"site formula calibrated on only {formula.nights} nights")
    return Projection("site_formula", predicted, max(formula.residual_sd, 0.3), tuple(notes))


@dataclass(frozen=True, slots=True)
class CoolingCurve:
    """T(t) = t0 - k * sqrt(hours since sunset), the usual clear calm night shape."""

    t0_c: float
    k: float
    r2: float
    residual_sd: float
    hours_observed: float

    def at(self, hours: float) -> float:
        return self.t0_c - self.k * math.sqrt(max(hours, 0.0))


def fit_cooling_curve(readings: Sequence[Reading], sunset: datetime, min_points: int = 4) -> CoolingCurve:
    pts = [
        ((r.observed_at - sunset).total_seconds() / 3600.0, r.air_temp_c)
        for r in readings
        if r.air_temp_c is not None and r.observed_at >= sunset
    ]
    if len(pts) < min_points:
        raise ValueError(f"need {min_points} readings after sunset, have {len(pts)}")
    xs = [math.sqrt(h) for h, _ in pts]
    ys = [t for _, t in pts]
    fit = least_squares(xs, ys)
    return CoolingCurve(fit.intercept, -fit.slope, fit.r2, fit.residual_sd, max(h for h, _ in pts))


def curve_projection(
    curve: CoolingCurve,
    sunset: datetime,
    sunrise: datetime,
    dew_point_c: float | None = None,
    latent_damping: float = 0.5,
) -> Projection:
    night_hours = (sunrise - sunset).total_seconds() / 3600.0
    raw = curve.at(night_hours)
    notes: list[str] = []
    if curve.k <= 0:
        notes.append("temperature not falling; curve projection held flat")
        raw = curve.t0_c
    projected = raw
    if dew_point_c is not None and raw < dew_point_c:
        projected = dew_point_c - (dew_point_c - raw) * latent_damping
        notes.append("projection crosses dew point; latent heat damping applied")
    stretch = night_hours / max(curve.hours_observed, 0.25)
    sd = max(curve.residual_sd, 0.2) * math.sqrt(stretch)
    if curve.r2 < 0.6:
        sd *= 1.5
        notes.append(f"poor curve fit (r2={curve.r2:.2f})")
    return Projection("cooling_curve", projected, sd, tuple(notes))


def forecast_night(
    sunset: datetime,
    sunrise: datetime,
    readings: Sequence[Reading],
    formula: SiteFormula | None = None,
) -> OvernightForecast:
    if sunrise <= sunset:
        raise ValueError("sunrise must follow sunset")
    out = OvernightForecast(sunset, sunrise)
    ordered = sorted((r for r in readings if r.air_temp_c is not None), key=lambda r: r.observed_at)
    at_sunset = _nearest(ordered, sunset, timedelta(minutes=45))
    dew = at_sunset.resolved_dew_point() if at_sunset else None
    if formula is not None and at_sunset is not None and dew is not None:
        out.projections.append(site_projection(formula, at_sunset.air_temp_c, dew))
    try:
        curve = fit_cooling_curve(ordered, sunset)
    except ValueError:
        curve = None
    if curve is not None:
        out.projections.append(curve_projection(curve, sunset, sunrise, dew))
    return out


def _nearest(readings: Sequence[Reading], when: datetime, tolerance: timedelta) -> Reading | None:
    best: Reading | None = None
    best_gap = tolerance
    for r in readings:
        gap = abs(r.observed_at - when)
        if gap <= best_gap:
            best, best_gap = r, gap
    return best
