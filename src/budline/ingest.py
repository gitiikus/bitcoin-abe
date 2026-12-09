from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from budline import calibration
from budline.db import readings as repo
from budline.db.models import StationRow
from budline.stations.importers import ImportResult, importer_for
from budline.stations.qc import QcConfig, QcIssue, QualityControl
from budline.stations.readings import Reading, ReadingFlag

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


def parse_file(station: StationRow, text: str, tz: ZoneInfo, importer=None) -> tuple[ImportResult, str]:
    importer = importer or importer_for(station.format, tz, station.upper_column, text)
    if importer is None:
        raise IngestError(f"cannot tell what format this file is for station {station.code}")
    return importer.parse(text, station.code), importer.name


def ingest_file(
    session: Session,
    station: StationRow,
    text: str,
    tz: ZoneInfo,
    now: datetime,
    importer=None,
) -> tuple[ImportResult, IngestReport]:
    parsed, source = parse_file(station, text, tz, importer)
    return parsed, ingest_readings(session, station, parsed.readings, now, source=source)


@dataclass
class BackfillReport:
    station: str
    chunks: int = 0
    days: set = field(default_factory=set)
    totals: IngestReport | None = None


def backfill(
    session: Session,
    station: StationRow,
    readings: Sequence[Reading],
    tz: ZoneInfo,
    now: datetime,
    chunk: int = 2000,
    on_chunk: Callable[[int], None] | None = None,
) -> BackfillReport:
    """Load a past season in chunks, oldest first, flagged so reports can tell it apart.

    Each chunk is screened against the one before it, so a whole year of
    one-minute data does not have to fit through QC in one go. Local days
    touched are returned so their rollups can be rebuilt.
    """
    out = BackfillReport(station.code, totals=IngestReport(station.code))
    ordered = sorted((r.with_flags(ReadingFlag.BACKFILL) for r in readings), key=lambda r: r.observed_at)
    for i in range(0, len(ordered), chunk):
        part = ordered[i : i + chunk]
        rep = ingest_readings(session, station, part, now, source="backfill")
        for name in ("received", "stored", "duplicates", "rejected", "partial", "wrong_station"):
            setattr(out.totals, name, getattr(out.totals, name) + getattr(rep, name))
        out.totals.issues.extend(rep.issues)
        out.days.update(r.observed_at.astimezone(tz).date() for r in part)
        out.chunks += 1
        if on_chunk is not None:
            on_chunk(out.chunks)
    return out


