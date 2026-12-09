from __future__ import annotations

from collections.abc import Sequence

from budline.forecast.overnight import Projection
from budline.forecast.providers import ForecastError, HourlyPoint
from budline.solar import Night

__all__ = ["ForecastError", "HourlyPoint", "night_projection"]


def night_projection(points: Sequence[HourlyPoint], night: Night, bias_c: float = 0.0) -> Projection | None:
    """Lowest forecast hour in the night, nudged by the site's usual bias against the forecast.

    Gridded forecasts run warm in frost pockets, so callers pass a bias learned
    from past nights. The spread is wide on purpose: an hourly grid cell is not
    an orchard block.
    """
    inside = [p for p in points if night.contains(p.at)]
    temps = [p.temp_c for p in inside if p.temp_c is not None]
    if len(temps) < 3:
        return None
    notes = []
    if sum(1 for p in inside if p.wind_mps is not None and p.wind_mps < 1.5) >= max(1, len(temps) / 2):
        notes.append("forecast calm most of the night")
    if sum(1 for p in inside if p.sky_pct is not None and p.sky_pct < 25) >= max(1, len(temps) / 2):
        notes.append("forecast clear skies")
    return Projection("external", min(temps) + bias_c, 1.2, tuple(notes))
