from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from budline.stations.fields import FIELDS, MEASURED_FIELDS, FieldSpec
from budline.stations.readings import Reading, ReadingFlag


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

    @classmethod
    def from_settings(cls, settings) -> QcConfig:
        qs = settings.qc
        cfg = cls(
            max_future_skew=timedelta(minutes=qs.max_future_skew_minutes),
            step_window=timedelta(minutes=qs.step_window_minutes),
            low_battery_v=qs.low_battery_v,
        )
        for name, changes in qs.overrides.items():
            cfg.tune(name, **changes)
        return cfg

    def tune(self, name: str, **changes) -> QcConfig:
        if name not in self.fields:
            raise KeyError(f"unknown field {name!r}")
        self.fields[name] = self.fields[name].tuned(**changes)
        return self


@dataclass(frozen=True, slots=True)
class QcResult:
    reading: Reading
    issues: tuple[QcIssue, ...] = ()

    @property
    def rejected(self) -> bool:
        return self.reading.rejected

    def codes(self) -> list[tuple[str, str]]:
        return [(i.field, i.code) for i in self.issues]

    def has(self, code: str, field: str | None = None) -> bool:
        return any(i.code == code and (field is None or i.field == field) for i in self.issues)

    @property
    def duplicate(self) -> bool:
        return self.has("duplicate")


@dataclass
class _Screen:
    reading: Reading
    issues: list[QcIssue] = field(default_factory=list)
    dropped: set[str] = field(default_factory=set)

    def flag(self, fld: str, code: str, severity: Severity, detail: str = "") -> None:
        r = self.reading
        self.issues.append(QcIssue(r.station_id, r.observed_at, fld, code, severity, detail))

    def drop(self, fld: str, code: str, detail: str = "") -> None:
        self.flag(fld, code, Severity.REJECT, detail)
        self.dropped.add(fld)

    def cleaned(self) -> Reading:
        out = self.reading
        if self.dropped:
            out = out.without(*self.dropped).with_flags(ReadingFlag.PARTIAL)
        if not out.has_any_measurement():
            out = out.with_flags(ReadingFlag.REJECTED)
        return out


@dataclass
class _History:
    last: Reading | None = None
    runs: dict[str, tuple[float, int]] = field(default_factory=dict)
    seen: deque[datetime] = field(default_factory=lambda: deque(maxlen=512))

    def bump_run(self, name: str, value: float) -> int:
        prev_value, count = self.runs.get(name, (None, 0))
        count = count + 1 if prev_value == value else 1
        self.runs[name] = (value, count)
        return count

    def absorb(self, reading: Reading) -> None:
        self.seen.append(reading.observed_at)
        self.last = reading if self.last is None else reading.carry_forward(self.last)


class QualityControl:
    """Stateful per-station screen. Feed readings oldest first."""

    def __init__(self, config: QcConfig | None = None) -> None:
        self.config = config or QcConfig()
        self._history: dict[str, _History] = {}

    def check(self, reading: Reading, now: datetime) -> QcResult:
        hist = self._history.setdefault(reading.station_id, _History())
        screen = _Screen(reading)

        if not self._screen_timestamp(screen, hist, now):
            return QcResult(reading.with_flags(ReadingFlag.REJECTED), tuple(screen.issues))
        self._screen_fields(screen, hist)
        self._screen_cross(screen)

        cleaned = screen.cleaned()
        if cleaned.rejected:
            hist.seen.append(reading.observed_at)
        else:
            hist.absorb(cleaned)
        return QcResult(cleaned, tuple(screen.issues))

    def prime(self, recent: Iterable[Reading]) -> int:
        """Load already-accepted readings as history without screening them again.

        A worker that restarts mid-night would otherwise lose its spike baseline
        and wave through the first bad value it sees.
        """
        count = 0
        for r in sorted(recent, key=lambda x: x.observed_at):
            hist = self._history.setdefault(r.station_id, _History())
            if r.observed_at in hist.seen:
                continue
            for name in MEASURED_FIELDS:
                value = getattr(r, name)
                if value is not None:
                    hist.bump_run(name, value)
            hist.absorb(r)
            count += 1
        return count

    def _screen_timestamp(self, screen: _Screen, hist: _History, now: datetime) -> bool:
        at = screen.reading.observed_at
        if at > now + self.config.max_future_skew:
            screen.flag("observed_at", "future_timestamp", Severity.REJECT, at.isoformat())
            return False
        if at in hist.seen:
            screen.flag("observed_at", "duplicate", Severity.REJECT)
            return False
        if hist.last is not None and at < hist.last.observed_at:
            screen.flag("observed_at", "out_of_order", Severity.WARN, hist.last.observed_at.isoformat())
        return True

    def _screen_fields(self, screen: _Screen, hist: _History) -> None:
        reading = screen.reading
        for name in MEASURED_FIELDS:
            value = getattr(reading, name)
            spec = self.config.fields.get(name)
            if value is None or spec is None:
                continue
            if not spec.lo <= value <= spec.hi:
                screen.drop(name, "out_of_range", f"{value} not in [{spec.lo}, {spec.hi}]")
            elif spec.max_step is not None and self._spiked(hist.last, reading, name, spec.max_step):
                screen.drop(name, "spike", f"jump to {value}")
            elif spec.stuck_after is not None and hist.bump_run(name, value) >= spec.stuck_after:
                screen.flag(name, "stuck", Severity.WARN, f"{value} repeated {spec.stuck_after}+ times")

    def _screen_cross(self, screen: _Screen) -> None:
        r = screen.reading
        if (
            r.air_temp_c is not None
            and r.dew_point_c is not None
            and "air_temp_c" not in screen.dropped
            and r.dew_point_c > r.air_temp_c + 0.5
        ):
            screen.drop("dew_point_c", "above_air_temp")
        if r.battery_v is not None and r.battery_v < self.config.low_battery_v:
            screen.flag("battery_v", "low_battery", Severity.WARN, f"{r.battery_v:.2f} V")

    def run(self, readings: Iterable[Reading], now: datetime) -> Iterator[QcResult]:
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
