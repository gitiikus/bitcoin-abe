from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from budline.numeric import least_squares
from budline.solar import Night
from budline.stations.series import Series

MIN_PAIRS = 24


@dataclass(frozen=True, slots=True)
class Pair:
    at: datetime
    reference_c: float
    probe_c: float
    wind_mps: float | None

    @property
    def diff_c(self) -> float:
        return self.probe_c - self.reference_c


@dataclass(frozen=True, slots=True)
class OffsetSuggestion:
    probe: str
    reference: str
    nights: int
    pairs: int
    mean_c: float
    cold_hours_mean_c: float
    sd_c: float
    slope: float
    confident: bool

    @property
    def suggested_c(self) -> float:
        """The cold-hour difference, rounded to a tenth. That is when the offset matters."""
        return round(self.cold_hours_mean_c, 1)


def pair_up(reference: Series, probe: Series, tolerance: timedelta = timedelta(minutes=6)) -> list[Pair]:
    out = []
    for r in probe:
        if r.air_temp_c is None:
            continue
        ref = reference.nearest(r.observed_at, tolerance, field="air_temp_c")
        if ref is None:
            continue
        out.append(Pair(r.observed_at, ref.air_temp_c, r.air_temp_c, ref.wind_speed_mps))
    return out


def radiative(pairs: Sequence[Pair], nights: Sequence[Night], calm_mps: float = 1.5) -> dict[str, list[Pair]]:
    """Keep pairs from inside a night with light wind, grouped by evening.

    Cold air only pools when the air is still. Windy nights mix the orchard
    and the offset collapses toward zero, which would wash out the estimate.
    """
    grouped: dict[str, list[Pair]] = {}
    for n in nights:
        hits = [p for p in pairs if n.contains(p.at) and (p.wind_mps is None or p.wind_mps <= calm_mps)]
        if hits:
            grouped[n.evening.isoformat()] = hits
    return grouped


def suggest(
    probe: str,
    reference: str,
    grouped: Mapping[str, Sequence[Pair]],
    cold_quantile: float = 0.25,
) -> OffsetSuggestion | None:
    pairs = [p for ps in grouped.values() for p in ps]
    if len(pairs) < MIN_PAIRS:
        return None
    diffs = [p.diff_c for p in pairs]
    mean = sum(diffs) / len(diffs)
    sd = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (len(diffs) - 1))
    cut = sorted(p.reference_c for p in pairs)[max(0, int(len(pairs) * cold_quantile) - 1)]
    cold = [p.diff_c for p in pairs if p.reference_c <= cut]
    try:
        slope = least_squares([p.reference_c for p in pairs], diffs).slope
    except ValueError:
        slope = 0.0
    confident = len(grouped) >= 3 and sd < 1.5
    return OffsetSuggestion(probe, reference, len(grouped), len(pairs), mean, sum(cold) / len(cold), sd, slope,
                            confident)


def suggest_from_db(
    session, farm, probe: str, reference: str, now: datetime, days: int = 21
) -> OffsetSuggestion | None:
    """Pull both stations' readings for the last few weeks and run the comparison."""
    from budline.db import readings as repo
    from budline.solar import frost_night

    start = now - timedelta(days=days)
    series = repo.series_for(session, farm.id, [probe, reference], start, now)
    if probe not in series or reference not in series:
        raise LookupError("probe or reference station not found")
    nights = [frost_night((start + timedelta(days=i)).date(), farm.lat, farm.lon) for i in range(days)]
    return suggest(probe, reference, radiative(pair_up(series[reference], series[probe]), nights))


def describe(s: OffsetSuggestion) -> str:
    word = "colder" if s.suggested_c < 0 else "warmer"
    confidence = "" if s.confident else " (not enough calm nights yet to trust this)"
    return (
        f"{s.probe} runs {abs(s.suggested_c):.1f}C {word} than {s.reference} in the coldest hours "
        f"over {s.nights} calm nights ({s.pairs} pairs, spread {s.sd_c:.1f}C){confidence}. "
        f"Suggested cold_offset_c = {s.suggested_c:+.1f}"
    )
