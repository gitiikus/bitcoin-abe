from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db import readings as repo
from budline.db.models import StationDayRow, StationRow
from budline.phenology.chill import chill_hours, utah_units
from budline.phenology.degree_days import DailyExtremes
from budline.stations.series import Series


def local_day_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), tzinfo=tz).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz).astimezone(UTC)
    return start, end


def expected_samples(series: Series, day_length: timedelta) -> int:
    times = [r.observed_at for r in series if r.air_temp_c is not None]
    if len(times) < 2:
        return max(len(times), 1)
    step = median((b - a).total_seconds() for a, b in zip(times, times[1:], strict=False)) or 60.0
    return max(1, round(day_length.total_seconds() / step))


@dataclass(frozen=True, slots=True)
class DaySummary:
    day: date
    tmin_c: float | None
    tmax_c: float | None
    tmean_c: float | None
    samples: int
    coverage: float
    chill_hours: float
    utah_units: float


def summarise_day(series: Series, day: date, tz: ZoneInfo, expected: int | None = None) -> DaySummary:
    start, end = local_day_bounds(day, tz)
    window = series.window(start, end - timedelta(microseconds=1))
    temps = [v for _, v in window.values("air_temp_c")]
    if not temps:
        return DaySummary(day, None, None, None, 0, 0.0, 0.0, 0.0)
    expected = expected or expected_samples(window, end - start)
    hourly = [v for _, v in window.resample("air_temp_c", timedelta(hours=1), start=start)]
    return DaySummary(
        day,
        min(temps),
        max(temps),
        sum(temps) / len(temps),
        len(temps),
        min(1.0, len(temps) / expected),
        chill_hours(hourly),
        utah_units(hourly),
    )


def rollup_station(session: Session, station: StationRow, tz: ZoneInfo, first: date, last: date) -> list[StationDayRow]:
    if last < first:
        raise ValueError("last day before first")
    lo, _ = local_day_bounds(first, tz)
    _, hi = local_day_bounds(last, tz)
    series = Series(repo.readings_between(session, station, lo, hi))
    existing = {
        r.day: r
        for r in session.scalars(
            select(StationDayRow).where(
                StationDayRow.station_id == station.id, StationDayRow.day >= first, StationDayRow.day <= last
            )
        )
    }
    out = []
    day = first
    while day <= last:
        summary = summarise_day(series, day, tz)
        row = existing.get(day) or StationDayRow(station_id=station.id, day=day)
        row.tmin_c, row.tmax_c, row.tmean_c = summary.tmin_c, summary.tmax_c, summary.tmean_c
        row.samples, row.coverage = summary.samples, summary.coverage
        row.chill_hours, row.utah_units = summary.chill_hours, summary.utah_units
        session.add(row)
        out.append(row)
        day += timedelta(days=1)
    session.flush()
    return out


def daily_extremes(
    session: Session, station_id: int, first: date, last: date, min_coverage: float = 0.6
) -> list[DailyExtremes]:
    rows = session.scalars(
        select(StationDayRow)
        .where(StationDayRow.station_id == station_id, StationDayRow.day >= first, StationDayRow.day <= last)
        .order_by(StationDayRow.day)
    )
    return [
        DailyExtremes(r.day, r.tmin_c, r.tmax_c)
        for r in rows
        if r.coverage >= min_coverage and r.tmin_c is not None and r.tmax_c is not None
    ]


def missing_days(have: Iterable[DailyExtremes], first: date, last: date) -> int:
    got = {d.day for d in have}
    return sum(1 for i in range((last - first).days + 1) if first + timedelta(days=i) not in got)
