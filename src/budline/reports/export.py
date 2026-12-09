from __future__ import annotations

import csv
import io
from collections.abc import Iterable

from budline.reports.equipment_use import Prices, Usage
from budline.reports.frost_events import FrostEvent


def _rounded(v: float | None, digits: int = 2) -> str:
    return "" if v is None else f"{v:.{digits}f}"


def events_csv(events: Iterable[FrostEvent], tz=None) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["block", "started", "ended", "hours", "peak", "min_canopy_c", "min_margin_c",
                "longest_below_t10_min", "equipment_started"])
    for e in events:
        started = e.started_at.astimezone(tz) if tz else e.started_at
        ended = e.ended_at.astimezone(tz) if tz else e.ended_at
        w.writerow([
            e.block,
            started.isoformat(timespec="minutes"),
            ended.isoformat(timespec="minutes"),
            _rounded(e.duration.total_seconds() / 3600.0, 1),
            e.peak_level.label,
            _rounded(e.min_canopy_c, 1),
            _rounded(e.min_margin_c, 1),
            e.longest_below_t10_min,
            " ".join(sorted(e.equipment_started)),
        ])
    return buf.getvalue()


def usage_csv(rows: Iterable[Usage], prices: Prices | None = None) -> str:
    prices = prices or Prices()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["block", "equipment", "kind", "runs", "hours", "fuel", "fuel_unit", "kwh", "water_m3", "cost",
                "still_running"])
    for u in rows:
        w.writerow([
            u.block, u.equipment, u.kind, u.runs, _rounded(u.hours), _rounded(u.fuel, 1), u.fuel_unit,
            _rounded(u.kwh, 1), _rounded(u.water_m3, 1), _rounded(u.cost(prices)), "yes" if u.still_running else "",
        ])
    return buf.getvalue()
