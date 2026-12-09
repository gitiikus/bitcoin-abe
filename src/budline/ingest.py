from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from budline.db import readings as repo
from budline.db.models import StationRow
from budline.stations.importers import ImportResult, detect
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

    def merge(self, other: IngestReport) -> IngestReport:
        self.received += other.received
        self.stored += other.stored
        self.duplicates += other.duplicates
        self.rejected += other.rejected
        self.partial += other.partial
        self.wrong_station += other.wrong_station
        self.issues.extend(other.issues)
        return self


def ingest_readings(
    session: Session,
    station: StationRow,
    readings: Iterable[Reading],
    now: datetime,
    source: str = "push",
    qc_config: QcConfig | None = None,
) -> IngestReport:
    report = IngestReport(station.code)
    incoming: list[Reading] = []
    for r in readings:
        report.received += 1
        if r.station_id != station.code:
            report.wrong_station += 1
            continue
        incoming.append(r)
    if not incoming:
        return report

    times = [r.observed_at for r in incoming]
    already = repo.existing_times(session, station, times)
    fresh = []
    for r in incoming:
        if r.observed_at in already:
            report.duplicates += 1
        else:
            fresh.append(r)

    qc = QualityControl(qc_config)
    earliest = min(times)
    qc.prime(repo.readings_between(session, station, earliest - PRIME_WINDOW, earliest))

    newest: datetime | None = None
    for cleaned, issues in qc.run(fresh, now):
        for issue in issues:
            if issue.code == "duplicate":
                report.duplicates += 1
                continue
            report.issues.append(issue)
            session.add(repo.issue_row(issue, station.id))
        if cleaned.rejected:
            if not any(i.code == "duplicate" for i in issues):
                report.rejected += 1
            continue
        if cleaned.partial:
            report.partial += 1
        session.add(repo.to_row(cleaned, station.id, source))
        report.stored += 1
        if newest is None or cleaned.observed_at > newest:
            newest = cleaned.observed_at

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
    importer = importer or _importer_for(station, text, tz)
    if importer is None:
        raise IngestError(f"cannot tell what format this file is for station {station.code}")
    parsed = importer.parse(text, station.code)
    report = ingest_readings(session, station, parsed.readings, now, source=importer.name)
    return parsed, report


def _importer_for(station: StationRow, text: str, tz: ZoneInfo):
    from budline.stations.importers import Toa5Importer, WeatherLinkImporter

    if station.format == "toa5":
        return Toa5Importer(tz, upper_column=station.upper_column)
    if station.format == "weatherlink":
        return WeatherLinkImporter(tz)
    return detect(text, tz)
