from __future__ import annotations

import bisect
import math
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime, timedelta

from budline.stations.fields import MEASURED_FIELDS
from budline.stations.readings import Reading


class Series(Sequence[Reading]):
    """Readings for one station, kept sorted by time."""

    def __init__(self, readings: Iterable[Reading] = ()) -> None:
        items = sorted(readings, key=lambda r: r.observed_at)
        ids = {r.station_id for r in items}
        if len(ids) > 1:
            raise ValueError(f"series mixes stations: {sorted(ids)}")
        self._items = items
        self._times = [r.observed_at for r in items]

    def __len__(self) -> int:
        return len(self._items)

    def __getitem__(self, idx):  # type: ignore[override]
        return self._items[idx]

    def __iter__(self) -> Iterator[Reading]:
        return iter(self._items)

    @property
    def station_id(self) -> str | None:
        return self._items[0].station_id if self._items else None

    def latest(self, field: str | None = None) -> Reading | None:
        for r in reversed(self._items):
            if field is None or getattr(r, field) is not None:
                return r
        return None

    def window(self, start: datetime, end: datetime) -> Series:
        lo = bisect.bisect_left(self._times, start)
        hi = bisect.bisect_right(self._times, end)
        return Series(self._items[lo:hi])

    def since(self, start: datetime) -> Series:
        lo = bisect.bisect_left(self._times, start)
        return Series(self._items[lo:])

    def nearest(self, when: datetime, tolerance: timedelta, field: str | None = None) -> Reading | None:
        candidates = self.window(when - tolerance, when + tolerance)
        best: Reading | None = None
        best_gap: timedelta | None = None
        for r in candidates:
            if field is not None and getattr(r, field) is None:
                continue
            gap = abs(r.observed_at - when)
            if best_gap is None or gap < best_gap:
                best, best_gap = r, gap
        return best

    def values(self, field: str) -> list[tuple[datetime, float]]:
        _check_field(field)
        return [(r.observed_at, getattr(r, field)) for r in self._items if getattr(r, field) is not None]

    def lowest(self, field: str) -> tuple[datetime, float] | None:
        vals = self.values(field)
        return min(vals, key=lambda tv: tv[1]) if vals else None

    def highest(self, field: str) -> tuple[datetime, float] | None:
        vals = self.values(field)
        return max(vals, key=lambda tv: tv[1]) if vals else None

    def minutes_at_or_below(self, field: str, threshold: float, offset: float = 0.0) -> int:
        """Length of the unbroken stretch at or under threshold that ends at the newest value."""
        vals = [(t, v + offset) for t, v in self.values(field)]
        if not vals or vals[-1][1] > threshold:
            return 0
        start = vals[-1][0]
        for t, v in reversed(vals):
            if v > threshold:
                break
            start = t
        return int((vals[-1][0] - start) / timedelta(minutes=1))

    def gaps(self, longer_than: timedelta) -> list[tuple[datetime, datetime]]:
        return [(a, b) for a, b in zip(self._times, self._times[1:], strict=False) if b - a > longer_than]

    def resample(self, field: str, step: timedelta, start: datetime | None = None) -> list[tuple[datetime, float]]:
        """Mean of each step-wide bucket. Empty buckets are left out rather than invented."""
        vals = self.values(field)
        if not vals:
            return []
        origin = start or vals[0][0]
        buckets: dict[int, list[float]] = {}
        for t, v in vals:
            if t < origin:
                continue
            idx = math.floor((t - origin) / step)
            buckets.setdefault(idx, []).append(v)
        return [(origin + step * i, sum(b) / len(b)) for i, b in sorted(buckets.items())]


def by_station(readings: Iterable[Reading]) -> dict[str, Series]:
    grouped: dict[str, list[Reading]] = {}
    for r in readings:
        grouped.setdefault(r.station_id, []).append(r)
    return {sid: Series(rs) for sid, rs in grouped.items()}


def _check_field(field: str) -> None:
    if field not in MEASURED_FIELDS:
        raise ValueError(f"unknown field {field!r}")
