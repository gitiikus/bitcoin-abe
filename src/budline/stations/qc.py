from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from budline.stations.fields import FIELDS, MEASURED_FIELDS, FieldSpec
from budline.stations.readings import Reading


class Severity(StrEnum):
    WARN = "warn"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class QcIssue:
    station_id: str
    observed_at: datetime
    field: str
    code: str
    severity: Severity
    detail: str = ""


@dataclass
class QcConfig:
    fields: dict[str, FieldSpec] = field(default_factory=lambda: dict(FIELDS))
    max_future_skew: timedelta = timedelta(minutes=10)
    step_window: timedelta = timedelta(minutes=20)
    low_battery_v: float = 11.6

    def tune(self, name: str, **changes) -> QcConfig:
        if name not in self.fields:
            raise KeyError(f"unknown field {name!r}")
        self.fields[name] = self.fields[name].tuned(**changes)
        return self


@dataclass
class _History:
    last: Reading | None = None
    runs: dict[str, tuple[float, int]] = field(default_factory=dict)
    seen: deque[datetime] = field(default_factory=lambda: deque(maxlen=256))


class QualityControl:
    """Stateful per-station screen. Feed readings oldest first."""

    def __init__(self, config: QcConfig | None = None) -> None:
        self.config = config or QcConfig()
        self._history: dict[str, _History] = {}

    def check(self, reading: Reading, now: datetime) -> tuple[Reading, list[QcIssue]]:
        hist = self._history.setdefault(reading.station_id, _History())
        issues: list[QcIssue] = []

        def issue(fld: str, code: str, sev: Severity, detail: str = "") -> None:
            issues.append(QcIssue(reading.station_id, reading.observed_at, fld, code, sev, detail))

        if reading.observed_at > now + self.config.max_future_skew:
            issue("observed_at", "future_timestamp", Severity.REJECT, reading.observed_at.isoformat())
            return reading.with_flags("rejected"), issues
        if reading.observed_at in hist.seen:
            issue("observed_at", "duplicate", Severity.REJECT)
            return reading.with_flags("rejected"), issues
        if hist.last is not None and reading.observed_at < hist.last.observed_at:
            issue("observed_at", "out_of_order", Severity.WARN, hist.last.observed_at.isoformat())

        drop: set[str] = set()
        for name in MEASURED_FIELDS:
            value = getattr(reading, name)
            spec = self.config.fields.get(name)
            if value is None or spec is None:
                continue
            if not spec.lo <= value <= spec.hi:
                issue(name, "out_of_range", Severity.REJECT, f"{value} not in [{spec.lo}, {spec.hi}]")
                drop.add(name)
                continue
            if spec.max_step is not None and self._spiked(hist.last, reading, name, spec.max_step):
                issue(name, "spike", Severity.REJECT, f"jump to {value}")
                drop.add(name)
                continue
            if spec.stuck_after is not None and self._stuck(hist, name, value, spec.stuck_after):
                issue(name, "stuck", Severity.WARN, f"{value} repeated {spec.stuck_after}+ times")

        if (
            reading.air_temp_c is not None
            and reading.dew_point_c is not None
            and "air_temp_c" not in drop
            and reading.dew_point_c > reading.air_temp_c + 0.5
        ):
            issue("dew_point_c", "above_air_temp", Severity.REJECT)
            drop.add("dew_point_c")

        if reading.battery_v is not None and reading.battery_v < self.config.low_battery_v:
            issue("battery_v", "low_battery", Severity.WARN, f"{reading.battery_v:.2f} V")

        cleaned = reading.without(*drop) if drop else reading
        if drop:
            cleaned = cleaned.with_flags("partial")
        if not cleaned.has_any_measurement():
            cleaned = cleaned.with_flags("rejected")

        hist.seen.append(reading.observed_at)
        if "rejected" not in cleaned.flags:
            hist.last = cleaned if hist.last is None else _merge(hist.last, cleaned)
        return cleaned, issues

    def run(self, readings: Iterable[Reading], now: datetime) -> Iterator[tuple[Reading, list[QcIssue]]]:
        for r in sorted(readings, key=lambda x: (x.station_id, x.observed_at)):
            yield self.check(r, now)

    def reset(self, station_id: str | None = None) -> None:
        if station_id is None:
            self._history.clear()
        else:
            self._history.pop(station_id, None)

    def _spiked(self, last: Reading | None, reading: Reading, name: str, max_step: float) -> bool:
        if last is None:
            return False
        prev = getattr(last, name)
        if prev is None:
            return False
        gap = reading.observed_at - last.observed_at
        if gap <= timedelta(0) or gap > self.config.step_window:
            return False
        return abs(getattr(reading, name) - prev) > max_step

    @staticmethod
    def _stuck(hist: _History, name: str, value: float, after: int) -> bool:
        prev_value, count = hist.runs.get(name, (None, 0))
        count = count + 1 if prev_value == value else 1
        hist.runs[name] = (value, count)
        return count >= after


def _merge(previous: Reading, current: Reading) -> Reading:
    """Carry forward the last good value per field so spike checks keep a baseline."""
    values = {}
    for name in MEASURED_FIELDS:
        v = getattr(current, name)
        values[name] = v if v is not None else getattr(previous, name)
    return Reading(current.station_id, current.observed_at, flags=current.flags, **values)
