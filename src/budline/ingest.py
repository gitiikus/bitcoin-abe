from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from budline import calibration
from budline.db import readings as repo
from budline.db.models import StationRow
from budline.stations.importers import ImportResult, importer_for
from budline.stations.qc import QcConfig, QcIssue, QualityControl
from budline.stations.readings import Reading

PRIME_WINDOW = timedelta(hours=3)


@dataclass
class IngestReport:
    station: str
    received: int = 0
    stored: int = 0
    duplicates: int = 0
    rejected: int = 0
    partial: int = 0
    wrong_station: int = 0
    issues: list[QcIssue] = field(default_factory=list)

    def issue_counts(self) -> dict[str, int]:
        return dict(Counter(i.code for i in self.issues))


def _sort_out(session: Session, station: StationRow, readings: Iterable[Reading], report: IngestReport):
    """Drop readings for other stations and ones already stored. Returns what is left, oldest first."""
    mine = []
    for r in readings:
        report.received += 1
        if r.station_id == station.code:
            mine.append(r)
        else:
            report.wrong_station += 1
    already = repo.existing_times(session, station, [r.observed_at for r in mine])
    report.duplicates += sum(1 for r in mine if r.observed_at in already)
    return sorted((r for r in mine if r.observed_at not in already), key=lambda r: r.observed_at)


def _store(session: Session, station: StationRow, res, source: str, report: IngestReport) -> datetime | None:
    if res.duplicate:
        report.duplicates += 1
        return None
    for issue in res.issues:
        report.issues.append(issue)
        session.add(repo.issue_row(issue, station.id))
    if res.rejected:
        report.rejected += 1
        return None
    report.partial += int(res.reading.partial)
    report.stored += 1
    session.add(repo.to_row(res.reading, station.id, source))
    return res.reading.observed_at


def ingest_readings(
    session: Session,
    station: StationRow,
    readings: Iterable[Reading],
    now: datetime,
    source: str = "push",
    qc_config: QcConfig | None = None,
) -> IngestReport:
    """Calibrate, screen and store readings for one station.

    QC is primed with the stored hours just before the batch so spike
    checks have a baseline even right after a worker restart.
    """
    report = IngestReport(station.code)
    fresh = _sort_out(session, station, readings, report)
    if not fresh:
        return report
    cal = calibration.for_station(session, station)
    if cal:
        fresh = [cal.apply(r) for r in fresh]
    qc = QualityControl(qc_config)
    earliest = fresh[0].observed_at
    qc.prime(repo.readings_between(session, station, earliest - PRIME_WINDOW, earliest))
    stored = [at for res in qc.run(fresh, now) if (at := _store(session, station, res, source, report))]
    newest = max(stored, default=None)
    if newest is not None and (station.last_seen_at is None or newest > station.last_seen_at):
        station.last_seen_at = newest
    session.flush()
    return report


class IngestError(ValueError):
    pass


def ingest_file(
    session: Session,
    station: StationRow,
    text: str,
    tz: ZoneInfo,
    now: datetime,
    importer=None,
) -> tuple[ImportResult, IngestReport]:
    importer = importer or importer_for(station.format, tz, station.upper_column, text)
    if importer is None:
        raise IngestError(f"cannot tell what format this file is for station {station.code}")
    parsed = importer.parse(text, station.code)
    report = ingest_readings(session, station, parsed.readings, now, source=importer.name)
    return parsed, report
