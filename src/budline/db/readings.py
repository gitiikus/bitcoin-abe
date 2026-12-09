from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from budline.db.models import QcIssueRow, ReadingRow, StationRow
from budline.stations.fields import MEASURED_FIELDS
from budline.stations.qc import QcIssue
from budline.stations.readings import Reading
from budline.stations.series import Series


def to_reading(row: ReadingRow, code: str) -> Reading:
    flags = frozenset(f for f in row.flags.split(",") if f)
    return Reading(code, row.observed_at, flags=flags, **{f: getattr(row, f) for f in MEASURED_FIELDS})


def to_row(reading: Reading, station_pk: int, source: str) -> ReadingRow:
    return ReadingRow(
        station_id=station_pk,
        observed_at=reading.observed_at,
        flags=",".join(sorted(reading.flags)),
        source=source,
        **{f: getattr(reading, f) for f in MEASURED_FIELDS},
    )


def issue_row(issue: QcIssue, station_pk: int) -> QcIssueRow:
    return QcIssueRow(
        station_id=station_pk,
        observed_at=issue.observed_at,
        field=issue.field,
        code=issue.code,
        severity=issue.severity.value,
        detail=issue.detail,
    )


def station_by_code(session: Session, farm_id: int, code: str) -> StationRow | None:
    return session.scalar(select(StationRow).where(StationRow.farm_id == farm_id, StationRow.code == code))


def readings_between(session: Session, station: StationRow, start: datetime, end: datetime) -> list[Reading]:
    rows = session.scalars(
        select(ReadingRow)
        .where(ReadingRow.station_id == station.id, ReadingRow.observed_at >= start, ReadingRow.observed_at <= end)
        .order_by(ReadingRow.observed_at)
    )
    return [to_reading(r, station.code) for r in rows]


def existing_times(session: Session, station: StationRow, times: Sequence[datetime]) -> set[datetime]:
    if not times:
        return set()
    lo, hi = min(times), max(times)
    rows = session.scalars(
        select(ReadingRow.observed_at).where(
            ReadingRow.station_id == station.id,
            ReadingRow.observed_at >= lo,
            ReadingRow.observed_at <= hi,
        )
    )
    return set(rows)


def series_for(
    session: Session, farm_id: int, codes: Iterable[str], start: datetime, end: datetime
) -> dict[str, Series]:
    wanted = set(codes)
    if not wanted:
        return {}
    stations = session.scalars(
        select(StationRow).where(StationRow.farm_id == farm_id, StationRow.code.in_(wanted))
    ).all()
    by_pk = {s.id: s.code for s in stations}
    rows = session.scalars(
        select(ReadingRow)
        .where(ReadingRow.station_id.in_(by_pk), ReadingRow.observed_at >= start, ReadingRow.observed_at <= end)
        .order_by(ReadingRow.station_id, ReadingRow.observed_at)
    )
    grouped: dict[str, list[Reading]] = {code: [] for code in by_pk.values()}
    for r in rows:
        grouped[by_pk[r.station_id]].append(to_reading(r, by_pk[r.station_id]))
    return {code: Series(rs) for code, rs in grouped.items()}


def latest_reading_time(session: Session, station: StationRow) -> datetime | None:
    return session.scalar(select(func.max(ReadingRow.observed_at)).where(ReadingRow.station_id == station.id))
