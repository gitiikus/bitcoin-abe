from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from budline.reports.equipment_use import Prices, Usage
from budline.reports.frost_events import FrostEvent

Column = tuple[str, Callable[[Any], Any]]


def _rounded(v: float | None, digits: int = 2) -> str:
    return "" if v is None else f"{v:.{digits}f}"


def to_csv(rows: Iterable[Any], columns: Sequence[Column]) -> str:
    """One header line from the column names, then one line per row from the getters."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([name for name, _ in columns])
    for row in rows:
        w.writerow([get(row) for _, get in columns])
    return buf.getvalue()


def _local(tz):
    def fmt(dt):
        return (dt.astimezone(tz) if tz else dt).isoformat(timespec="minutes")

    return fmt


def events_csv(events: Iterable[FrostEvent], tz=None) -> str:
    when = _local(tz)
    return to_csv(events, [
        ("block", lambda e: e.block),
        ("started", lambda e: when(e.started_at)),
        ("ended", lambda e: when(e.ended_at)),
        ("hours", lambda e: _rounded(e.duration.total_seconds() / 3600.0, 1)),
        ("peak", lambda e: e.peak_level.label),
        ("min_canopy_c", lambda e: _rounded(e.min_canopy_c, 1)),
        ("min_margin_c", lambda e: _rounded(e.min_margin_c, 1)),
        ("longest_below_t10_min", lambda e: e.longest_below_t10_min),
        ("equipment_started", lambda e: " ".join(sorted(e.equipment_started))),
    ])


def usage_csv(rows: Iterable[Usage], prices: Prices | None = None) -> str:
    prices = prices or Prices()
    return to_csv(rows, [
        ("block", lambda u: u.block),
        ("equipment", lambda u: u.equipment),
        ("kind", lambda u: u.kind),
        ("runs", lambda u: u.runs),
        ("hours", lambda u: _rounded(u.hours)),
        ("fuel", lambda u: _rounded(u.fuel, 1)),
        ("fuel_unit", lambda u: u.fuel_unit),
        ("kwh", lambda u: _rounded(u.kwh, 1)),
        ("water_m3", lambda u: _rounded(u.water_m3, 1)),
        ("cost", lambda u: _rounded(u.cost(prices))),
        ("still_running", lambda u: "yes" if u.still_running else ""),
    ])


def damage_csv(rows: Iterable[tuple[str, Any]]) -> str:
    """rows are (block code, damage.Comparison) pairs."""
    return to_csv(rows, [
        ("block", lambda r: r[0]),
        ("night_of", lambda r: r[1].night_of.isoformat()),
        ("stage", lambda r: r[1].stage),
        ("min_canopy_c", lambda r: _rounded(r[1].min_canopy_c, 1)),
        ("expected_kill", lambda r: _rounded(r[1].expected_kill)),
        ("observed_kill", lambda r: _rounded(r[1].observed_kill)),
        ("buds_cut", lambda r: r[1].buds_cut),
    ])


def seasons_csv(rows) -> str:
    return to_csv(rows, [
        ("station", lambda r: r.station),
        ("season", lambda r: r.season),
        ("days", lambda r: r.days),
        ("coverage", lambda r: _rounded(r.coverage)),
        ("min_c", lambda r: _rounded(r.min_c, 1)),
        ("min_on", lambda r: r.min_on.isoformat() if r.min_on else ""),
        ("frost_days_0", lambda r: r.frost_days[0.0]),
        ("frost_days_-2.2", lambda r: r.frost_days[-2.2]),
        ("frost_days_-4", lambda r: r.frost_days[-4.0]),
        ("last_spring_frost", lambda r: r.last_spring_frost.isoformat() if r.last_spring_frost else ""),
        ("first_autumn_frost", lambda r: r.first_autumn_frost.isoformat() if r.first_autumn_frost else ""),
        ("chill_hours", lambda r: _rounded(r.chill_hours, 0)),
        ("utah_units", lambda r: _rounded(r.utah_units, 0)),
        ("gdd_to_apr1", lambda r: _rounded(r.gdd_to_apr1, 1)),
    ])
