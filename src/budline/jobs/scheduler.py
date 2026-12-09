from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db.models import FarmRow, ScheduleStateRow
from budline.jobs import queue
from budline.jobs.handlers import (
    CALIBRATE_SITES,
    EQUIPMENT_CHECK,
    ESCALATE,
    EVALUATE_FARM,
    FETCH_FORECAST,
    NIGHT_DIGEST,
    PURGE_JOBS,
    ROLLUP_DAYS,
    SEND_DELIVERIES,
    STATION_CHECK,
    SUPPLY_CHECK,
)
from budline.solar import night_for

log = logging.getLogger("budline.scheduler")


@dataclass(frozen=True, slots=True)
class Season:
    """Months when frost nights matter. Wraps the year end for southern hemisphere farms."""

    start: tuple[int, int] = (2, 15)
    end: tuple[int, int] = (6, 1)

    def contains(self, day: date) -> bool:
        key = (day.month, day.day)
        if self.start <= self.end:
            return self.start <= key <= self.end
        return key >= self.start or key <= self.end


@dataclass(frozen=True)
class Task:
    name: str
    kind: str
    night_every: timedelta | None
    day_every: timedelta | None
    priority: int = 100
    per_farm: bool = True
    daily_at: time | None = None
    season_only: bool = False

    def interval(self, at_night: bool, in_season: bool) -> timedelta | None:
        if not in_season:
            return self.day_every
        return self.night_every if at_night else self.day_every


DEFAULT_TASKS: tuple[Task, ...] = (
    Task("evaluate", EVALUATE_FARM, timedelta(minutes=5), timedelta(minutes=30), priority=50),
    Task("stations", STATION_CHECK, timedelta(minutes=10), timedelta(hours=1)),
    Task("equipment", EQUIPMENT_CHECK, timedelta(minutes=5), timedelta(minutes=30), priority=40, season_only=True),
    Task("supplies", SUPPLY_CHECK, timedelta(minutes=30), timedelta(hours=3), priority=60, season_only=True),
    Task("escalate", ESCALATE, timedelta(minutes=2), timedelta(minutes=10), priority=20),
    Task("send", SEND_DELIVERIES, timedelta(minutes=1), timedelta(minutes=5), priority=10, per_farm=False),
    Task("purge", PURGE_JOBS, None, None, per_farm=False, daily_at=time(11, 0)),
    Task("rollup", ROLLUP_DAYS, timedelta(hours=6), timedelta(hours=6), priority=150),
    Task("forecast", FETCH_FORECAST, timedelta(hours=1), timedelta(hours=3), priority=120),
    Task("calibrate", CALIBRATE_SITES, None, None, daily_at=time(10, 0), season_only=True),
    Task("digest", NIGHT_DIGEST, None, None, daily_at=time(7, 30), season_only=True),
)


@dataclass
class TickReport:
    enqueued: list[str] = field(default_factory=list)
    skipped: int = 0


class Scheduler:
    def __init__(self, tasks: Iterable[Task] = DEFAULT_TASKS, season: Season | None = None) -> None:
        self.tasks = list(tasks)
        self.season = season or Season()

    def run_forever(
        self,
        db,
        clock: Callable[[], datetime],
        sleep: Callable[[float], None],
        stop: Callable[[], bool],
        every_s: float = 30.0,
    ) -> int:
        ticks = 0
        while not stop():
            try:
                with db.transaction() as s:
                    report = self.tick(s, clock())
            except Exception:
                log.exception("scheduler tick failed")
            else:
                if report.enqueued:
                    log.info("queued", extra={"tasks": report.enqueued, "skipped": report.skipped})
            ticks += 1
            sleep(every_s)
        return ticks

    def tick(self, session: Session, now: datetime) -> TickReport:
        t = _Tick(session, now, {r.task: r for r in session.scalars(select(ScheduleStateRow))})
        farms = session.scalars(select(FarmRow).order_by(FarmRow.id)).all()
        night_any = False
        season_any = not farms
        for farm in farms:
            at_night, in_season = self._farm_mode(farm, now)
            night_any |= at_night and in_season
            season_any |= in_season
            for task in self.tasks:
                if not task.per_farm or (task.season_only and not in_season):
                    continue
                if task.daily_at is not None:
                    t.daily(task, farm.id, ZoneInfo(farm.timezone))
                else:
                    t.every(task, task.interval(at_night, in_season), farm.id)
        for task in self.tasks:
            if task.per_farm:
                continue
            if task.daily_at is not None:
                t.daily(task, None, UTC)
            else:
                t.every(task, task.interval(night_any, season_any), None)
        session.flush()
        return t.report

    def _farm_mode(self, farm: FarmRow, now: datetime) -> tuple[bool, bool]:
        tz = ZoneInfo(farm.timezone)
        night = night_for(now, farm.lat, farm.lon, tz)
        early = night.sunset - timedelta(hours=1)
        late = night.sunrise + timedelta(hours=2)
        return early <= now <= late, self.season.contains(now.astimezone(tz).date())


@dataclass
class _Tick:
    session: Session
    now: datetime
    state: dict[str, ScheduleStateRow]
    report: TickReport = field(default_factory=TickReport)

    def every(self, task: Task, interval: timedelta | None, farm_id: int | None) -> None:
        key = task.name if farm_id is None else f"{task.name}:{farm_id}"
        row = self.state.get(key)
        if interval is None or (row is not None and self.now - row.last_enqueued_at < interval):
            self.report.skipped += 1
            return
        self._enqueue(task, key, {} if farm_id is None else {"farm_id": farm_id})

    def daily(self, task: Task, farm_id: int | None, tz: tzinfo) -> None:
        """Once per day at daily_at in tz (the farm's own zone for per-farm tasks)."""
        key = task.name if farm_id is None else f"{task.name}:{farm_id}"
        row = self.state.get(key)
        local = self.now.astimezone(tz)
        today_at = datetime.combine(local.date(), task.daily_at, tzinfo=tz)
        if self.now < today_at or (row is not None and row.last_enqueued_at >= today_at):
            self.report.skipped += 1
            return
        self._enqueue(task, key, {} if farm_id is None else {"farm_id": farm_id})

    def _enqueue(self, task: Task, key: str, payload: dict) -> None:
        job = queue.enqueue(self.session, task.kind, payload, now=self.now, priority=task.priority, dedupe_key=key)
        row = self.state.get(key)
        if row is None:
            row = self.state[key] = ScheduleStateRow(task=key, last_enqueued_at=self.now, last_job_id=job.id)
            self.session.add(row)
        row.last_enqueued_at = self.now
        row.last_job_id = job.id
        self.report.enqueued.append(key)