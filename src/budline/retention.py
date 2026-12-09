from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from budline.db.models import ReadingRow, StationRow


@dataclass
class ThinReport:
    station: str
    kept: int = 0
    removed: int = 0


def thin_station(session: Session, station: StationRow, before: datetime, bucket: timedelta) -> ThinReport:
    """Keep one reading per bucket for everything older than before: the coldest one.

    Frost questions are about minimums, so the coldest reading in each half
    hour is what survives. Buckets with no air temperature keep their first row.
    """
    report = ThinReport(station.code)
    rows = session.execute(
        select(ReadingRow.id, ReadingRow.observed_at, ReadingRow.air_temp_c)
        .where(ReadingRow.station_id == station.id, ReadingRow.observed_at < before)
        .order_by(ReadingRow.observed_at)
    ).all()
    keep: dict[int, tuple[int, float]] = {}
    step = bucket.total_seconds()
    for rid, at, temp in rows:
        key = math.floor(at.timestamp() / step)
        score = temp if temp is not None else math.inf
        best = keep.get(key)
        if best is None or score < best[1]:
            keep[key] = (rid, score)
    survivors = {rid for rid, _ in keep.values()}
    doomed = [rid for rid, _, _ in rows if rid not in survivors]
    for i in range(0, len(doomed), 500):
        session.execute(delete(ReadingRow).where(ReadingRow.id.in_(doomed[i : i + 500])))
    report.kept = len(survivors)
    report.removed = len(doomed)
    return report


def thin_farm(session: Session, farm_id: int, now: datetime, raw_days: int, bucket_minutes: int) -> list[ThinReport]:
    before = now - timedelta(days=raw_days)
    stations = session.scalars(select(StationRow).where(StationRow.farm_id == farm_id).order_by(StationRow.code))
    return [thin_station(session, st, before, timedelta(minutes=bucket_minutes)) for st in stations]
