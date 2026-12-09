from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from budline.db import readings as repo
from budline.db.models import QcIssueRow, StationRow
from budline.stations.importers import ImportResult, detect
from budline.stations.qc import QcConfig, QcIssue, QualityControl, Severity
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


class HealthStatus(StrEnum):
    OK = "ok"
    STALE = "stale"
    OFFLINE = "offline"
    LOW_BATTERY = "low_battery"
    NEVER_SEEN = "never_seen"


@dataclass(frozen=True, slots=True)
class StationHealth:
    code: str
    status: HealthStatus
    last_seen_at: datetime | None
    minutes_silent: int | None
    battery_v: float | None
    issues_24h: int
    rejects_24h: int


@dataclass(frozen=True, slots=True)
class HealthPolicy:
    stale_after: timedelta = timedelta(minutes=20)
    offline_after: timedelta = timedelta(hours=3)
    low_battery_v: float = 11.6

    @classmethod
    def from_settings(cls, settings) -> HealthPolicy:
        return cls(
            stale_after=timedelta(minutes=settings.stale_station_minutes),
            offline_after=timedelta(minutes=settings.qc.offline_minutes),
            low_battery_v=settings.qc.low_battery_v,
        )

    def status(self, gap: timedelta | None, battery_v: float | None) -> HealthStatus:
        if gap is None:
            return HealthStatus.NEVER_SEEN
        if gap > self.offline_after:
            return HealthStatus.OFFLINE
        if gap > self.stale_after:
            return HealthStatus.STALE
        if battery_v is not None and battery_v < self.low_battery_v:
            return HealthStatus.LOW_BATTERY
        return HealthStatus.OK


def _issue_counts(session: Session, since: datetime, severity: Severity | None = None) -> dict[int, int]:
    stmt = select(QcIssueRow.station_id, func.count()).where(QcIssueRow.observed_at >= since)
    if severity is not None:
        stmt = stmt.where(QcIssueRow.severity == severity.value)
    return dict(session.execute(stmt.group_by(QcIssueRow.station_id)).all())


def station_health(
    session: Session,
    farm_id: int,
    now: datetime,
    policy: HealthPolicy | None = None,
) -> list[StationHealth]:
    policy = policy or HealthPolicy()
    stations = session.scalars(
        select(StationRow).where(StationRow.farm_id == farm_id, StationRow.active.is_(True)).order_by(StationRow.code)
    ).all()
    since = now - timedelta(hours=24)
    counts = _issue_counts(session, since)
    rejects = _issue_counts(session, since, Severity.REJECT)
    out = []
    for st in stations:
        recent = repo.readings_between(session, st, now - policy.offline_after, now)
        battery = next((r.battery_v for r in reversed(recent) if r.battery_v is not None), None)
        gap = now - st.last_seen_at if st.last_seen_at is not None else None
        silent = int(gap.total_seconds() // 60) if gap is not None else None
        out.append(
            StationHealth(
                st.code,
                policy.status(gap, battery),
                st.last_seen_at,
                silent,
                battery,
                counts.get(st.id, 0),
                rejects.get(st.id, 0),
            )
        )
    return out
