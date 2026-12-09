from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from budline.db import readings as repo
from budline.db.models import QcIssueRow, StationRow
from budline.stations.qc import Severity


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
