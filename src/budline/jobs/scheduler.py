from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db.models import FarmRow, ScheduleStateRow
from budline.jobs import queue
from budline.jobs.handlers import (
    ESCALATE,
    EVALUATE_FARM,
    PURGE_JOBS,
    ROLLUP_DAYS,
    SEND_DELIVERIES,
    STATION_CHECK,
)
from budline.solar import night_for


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

    def interval(self, at_night: bool, in_season: bool) -> timedelta | None:
        if not in_season:
            return self.day_every
        return self.night_every if at_night else self.day_every


DEFAULT_TASKS: tuple[Task, ...] = (
    Task("evaluate", EVALUATE_FARM, timedelta(minutes=5), timedelta(minutes=30), priority=50),
    Task("stations", STATION_CHECK, timedelta(minutes=10), timedelta(hours=1)),
    Task("escalate", ESCALATE, timedelta(minutes=2), timedelta(minutes=10), priority=20),
    Task("send", SEND_DELIVERIES, timedelta(minutes=1), timedelta(minutes=5), priority=10, per_farm=False),
    Task("purge", PURGE_JOBS, None, None, per_farm=False, daily_at=time(11, 0)),
    Task("rollup", ROLLUP_DAYS, timedelta(hours=6), timedelta(hours=6), priority=150),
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
            with db.transaction() as s:
                self.tick(s, clock())
            ticks += 1
            sleep(every_s)
        return ticks

    def tick(self, session: Session, now: datetime) -> TickReport:
        report = TickReport()
        farms = session.scalars(select(FarmRow).order_by(FarmRow.id)).all()
        state = {r.task: r for r in session.scalars(select(ScheduleStateRow))}
        night_any = False
        season_any = False
        for farm in farms:
            at_night, in_season = self._farm_mode(farm, now)
            night_any |= at_night and in_season
            season_any |= in_season
            for task in self.tasks:
                if task.per_farm and task.daily_at is None:
                    self._maybe(session, state, report, task, now, at_night, in_season, farm.id)
        for task in self.tasks:
            if task.daily_at is not None:
                self._daily(session, state, report, task, now)
            elif not task.per_farm:
                self._maybe(session, state, report, task, now, night_any, season_any or not farms, None)
        session.flush()
        return report

    def _farm_mode(self, farm: FarmRow, now: datetime) -> tuple[bool, bool]:
        tz = ZoneInfo(farm.timezone)
        night = night_for(now, farm.lat, farm.lon, tz)
        early = night.sunset - timedelta(hours=1)
        late = night.sunrise + timedelta(hours=2)
        return early <= now <= late, self.season.contains(now.astimezone(tz).date())

    def _maybe(self, session, state, report, task: Task, now, at_night, in_season, farm_id) -> None:
        every = task.interval(at_night, in_season)
        if every is None:
            report.skipped += 1
            return
        key = task.name if farm_id is None else f"{task.name}:{farm_id}"
        row = state.get(key)
        if row is not None and now - row.last_enqueued_at < every:
            report.skipped += 1
            return
        payload = {} if farm_id is None else {"farm_id": farm_id}
        job = queue.enqueue(session, task.kind, payload, now=now, priority=task.priority, dedupe_key=key)
        self._remember(session, state, key, now, job.id)
        report.enqueued.append(key)

    def _daily(self, session, state, report, task: Task, now: datetime) -> None:
        row = state.get(task.name)
        today_at = datetime.combine(now.date(), task.daily_at, tzinfo=now.tzinfo)
        if now < today_at or (row is not None and row.last_enqueued_at >= today_at):
            report.skipped += 1
            return
        job = queue.enqueue(session, task.kind, {}, now=now, priority=task.priority, dedupe_key=task.name)
        self._remember(session, state, task.name, now, job.id)
        report.enqueued.append(task.name)

    @staticmethod
    def _remember(session: Session, state: dict, key: str, now: datetime, job_id: int) -> None:
        row = state.get(key)
        if row is None:
            row = ScheduleStateRow(task=key, last_enqueued_at=now, last_job_id=job_id)
            session.add(row)
            state[key] = row
        else:
            row.last_enqueued_at = now
            row.last_job_id = job_id
