from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select

from budline.db.models import FarmRow, JobRow
from budline.jobs import Worker
from budline.jobs.handlers import build_registry
from budline.jobs.scheduler import DEFAULT_TASKS, Scheduler, Season, Task

NIGHT = datetime(2025, 4, 13, 10, 0, tzinfo=UTC)
NOON = datetime(2025, 4, 13, 19, 0, tzinfo=UTC)


@pytest.fixture
def farm(db):
    with db.transaction() as s:
        f = FarmRow(name="F", lat=47.42, lon=-120.31, timezone="America/Los_Angeles")
        s.add(f)
        s.flush()
        return f.id


def tick(db, sched, at):
    with db.transaction() as s:
        return sched.tick(s, at).enqueued


@pytest.mark.parametrize(
    ("start", "end", "day", "inside"),
    [((2, 15), (6, 1), date(2025, 4, 13), True), ((2, 15), (6, 1), date(2025, 8, 1), False),
     ((8, 20), (11, 15), date(2025, 9, 20), True), ((11, 1), (2, 1), date(2025, 1, 10), True),
     ((11, 1), (2, 1), date(2025, 6, 10), False)],
)
def test_season(start, end, day, inside):
    assert Season(start, end).contains(day) is inside


def test_first_tick_enqueues_everything_due(db, farm):
    got = tick(db, Scheduler(), NIGHT)
    assert sorted(got) == [
        f"equipment:{farm}",
        f"escalate:{farm}",
        f"evaluate:{farm}",
        f"forecast:{farm}",
        f"rollup:{farm}",
        "send",
        f"stations:{farm}",
        f"supplies:{farm}",
    ]


def test_night_cadence(db, farm):
    sched = Scheduler()
    tick(db, sched, NIGHT)
    assert tick(db, sched, NIGHT + timedelta(minutes=1)) == ["send"]
    later = tick(db, sched, NIGHT + timedelta(minutes=5))
    assert f"evaluate:{farm}" in later
    assert f"stations:{farm}" not in later


def test_day_cadence_is_slower(db, farm):
    sched = Scheduler()
    tick(db, sched, NOON)
    assert f"evaluate:{farm}" not in tick(db, sched, NOON + timedelta(minutes=10))
    assert f"evaluate:{farm}" in tick(db, sched, NOON + timedelta(minutes=31))


def test_out_of_season_uses_day_intervals(db, farm):
    sched = Scheduler(season=Season((9, 1), (10, 1)))
    tick(db, sched, NIGHT)
    assert f"evaluate:{farm}" not in tick(db, sched, NIGHT + timedelta(minutes=6))


def test_dedupe_keeps_one_waiting_job(db, farm):
    sched = Scheduler(tasks=[Task("evaluate", "evaluate_farm", timedelta(minutes=5), timedelta(minutes=5))])
    tick(db, sched, NIGHT)
    tick(db, sched, NIGHT + timedelta(minutes=6))
    with db.transaction() as s:
        assert len(s.scalars(select(JobRow)).all()) == 1


def test_daily_task_once_per_day(db, farm):
    sched = Scheduler(tasks=[Task("purge", "purge_jobs", None, None, per_farm=False, daily_at=time(11, 0))])
    assert tick(db, sched, datetime(2025, 4, 13, 10, 59, tzinfo=UTC)) == []
    assert tick(db, sched, datetime(2025, 4, 13, 11, 5, tzinfo=UTC)) == ["purge"]
    assert tick(db, sched, datetime(2025, 4, 13, 18, 0, tzinfo=UTC)) == []
    assert tick(db, sched, datetime(2025, 4, 14, 11, 0, tzinfo=UTC)) == ["purge"]


def test_state_survives_new_scheduler(db, farm):
    tick(db, Scheduler(), NIGHT)
    assert f"evaluate:{farm}" not in tick(db, Scheduler(), NIGHT + timedelta(minutes=2))


def test_task_without_interval_is_skipped():
    t = Task("x", "x", None, timedelta(hours=1))
    assert t.interval(True, True) is None
    assert t.interval(False, True) == timedelta(hours=1)
    assert t.interval(True, False) == timedelta(hours=1)


def test_scheduled_jobs_run(db, farm):
    tick(db, Scheduler(DEFAULT_TASKS), NIGHT)
    w = Worker(db, build_registry(), clock=lambda: NIGHT)
    assert w.drain() == 8
    with db.transaction() as s:
        assert {j.status for j in s.scalars(select(JobRow))} == {"done"}


def test_purge_job(db):
    from budline.jobs import enqueue
    from budline.jobs.queue import complete

    with db.transaction() as s:
        old = enqueue(s, "evaluate_farm", {}, now=NIGHT - timedelta(days=30))
        complete(s, old, NIGHT - timedelta(days=30))
        enqueue(s, "purge_jobs", {}, now=NIGHT)
    Worker(db, build_registry(), clock=lambda: NIGHT).drain()
    with db.transaction() as s:
        kinds = [j.kind for j in s.scalars(select(JobRow))]
        assert kinds == ["purge_jobs"]


def test_run_loop_stops(db, farm):
    calls = []
    n = Scheduler().run_forever(db, clock=lambda: NIGHT, sleep=calls.append, stop=lambda: len(calls) >= 3)
    assert n == 3
    assert calls == [30.0, 30.0, 30.0]
