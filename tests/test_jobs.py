from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from budline.db.models import JobRow
from budline.jobs import (
    Backoff,
    JobStatus,
    PermanentError,
    Registry,
    Worker,
    cancel,
    claim,
    enqueue,
    queue,
    recover_expired,
)

T0 = datetime(2025, 4, 12, 9, 0, tzinfo=UTC)


class Clock:
    def __init__(self, at=T0):
        self.at = at

    def __call__(self):
        return self.at

    def advance(self, **kw):
        self.at += timedelta(**kw)


@pytest.fixture
def clock():
    return Clock()


def jobs(db):
    with db.transaction() as s:
        return {j.id: (j.kind, j.status, j.attempts) for j in s.scalars(select(JobRow).order_by(JobRow.id))}


def test_backoff_grows_and_caps():
    b = Backoff(timedelta(seconds=10), 2.0, timedelta(minutes=1))
    assert [b.delay(n).total_seconds() for n in (1, 2, 3, 4, 5)] == [10, 20, 40, 60, 60]


def test_enqueue_dedupes_active_jobs(db):
    with db.transaction() as s:
        a = enqueue(s, "evaluate", {"farm": 1}, now=T0, dedupe_key="eval:1")
        b = enqueue(s, "evaluate", {"farm": 1}, now=T0, dedupe_key="eval:1")
        assert a.id == b.id
        a.status = JobStatus.DONE.value
        s.flush()
        c = enqueue(s, "evaluate", {"farm": 1}, now=T0, dedupe_key="eval:1")
        assert c.id != a.id


def test_claim_order_and_future_jobs(db):
    with db.transaction() as s:
        enqueue(s, "a", now=T0, priority=50, run_at=T0 + timedelta(minutes=5))
        low = enqueue(s, "b", now=T0, priority=200)
        high = enqueue(s, "c", now=T0, priority=10)
        got = claim(s, "w1", T0, timedelta(minutes=1))
        assert got.id == high.id
        assert got.status == "running"
        assert got.attempts == 1
        assert got.locked_by == "w1"
        assert claim(s, "w1", T0, timedelta(minutes=1)).id == low.id
        assert claim(s, "w1", T0, timedelta(minutes=1)) is None
        assert claim(s, "w1", T0 + timedelta(minutes=6), timedelta(minutes=1)).kind == "a"


def test_claim_filters_kinds(db):
    with db.transaction() as s:
        enqueue(s, "ingest", now=T0)
        assert claim(s, "w", T0, timedelta(minutes=1), kinds=["alert"]) is None
        assert claim(s, "w", T0, timedelta(minutes=1), kinds=["ingest"]) is not None


def test_fail_backs_off_then_dies(db):
    with db.transaction() as s:
        job = enqueue(s, "x", now=T0, max_attempts=2)
        claim(s, "w", T0, timedelta(minutes=1))
        queue.fail(s, job, T0, "boom", Backoff(timedelta(seconds=30)))
        assert job.status == "failed"
        assert job.run_at == T0 + timedelta(seconds=30)
        assert claim(s, "w", T0, timedelta(minutes=1)) is None
        claim(s, "w", T0 + timedelta(seconds=30), timedelta(minutes=1))
        queue.fail(s, job, T0, "boom again")
        assert job.status == "dead"
        assert job.last_error == "boom again"


def test_recover_expired_leases(db):
    with db.transaction() as s:
        enqueue(s, "x", now=T0, max_attempts=3)
        last = enqueue(s, "y", now=T0, max_attempts=1)
        claim(s, "gone", T0, timedelta(minutes=1))
        claim(s, "gone", T0, timedelta(minutes=1))
        assert recover_expired(s, T0 + timedelta(seconds=30)) == 0
        assert recover_expired(s, T0 + timedelta(minutes=2)) == 2
        assert s.get(JobRow, last.id).status == "dead"
        assert claim(s, "w", T0 + timedelta(minutes=2), timedelta(minutes=1)).kind == "x"


def test_cancel_only_waiting_jobs(db):
    with db.transaction() as s:
        a = enqueue(s, "x", now=T0)
        b = enqueue(s, "y", now=T0, priority=500)
        claim(s, "w", T0, timedelta(minutes=1))
        assert not cancel(s, a.id, T0)
        assert cancel(s, b.id, T0)
        assert not cancel(s, 999, T0)


def test_purge_finished(db):
    with db.transaction() as s:
        j = enqueue(s, "x", now=T0)
        queue.complete(s, j, T0)
        enqueue(s, "y", now=T0)
        assert queue.purge_finished(s, T0 + timedelta(days=1)) == 1


def test_registry_rejects_duplicates():
    reg = Registry()
    reg.register("a")(lambda ctx: None)
    with pytest.raises(ValueError):
        reg.register("a")(lambda ctx: None)
    assert reg.kinds() == ["a"]


def test_worker_runs_and_records_result(db, clock):
    reg = Registry()

    @reg.register("double")
    def double(ctx):
        return {"value": ctx.payload["n"] * 2}

    with db.transaction() as s:
        enqueue(s, "double", {"n": 21}, now=clock())
    w = Worker(db, reg, name="t", clock=clock)
    assert w.run_once()
    assert not w.run_once()
    with db.transaction() as s:
        job = s.scalar(select(JobRow))
        assert job.status == "done"
        assert job.result == {"value": 42}
        assert job.finished_at == T0
    assert w.stats.by_kind == {"double": 1}


def test_worker_failure_rolls_back_handler_writes(db, clock):
    reg = Registry()

    @reg.register("flaky")
    def flaky(ctx):
        ctx.enqueue("child", {})
        raise RuntimeError("logger offline")

    with db.transaction() as s:
        enqueue(s, "flaky", now=clock(), max_attempts=2)
    w = Worker(db, reg, name="t", clock=clock, backoff=Backoff(timedelta(seconds=5)))
    w.run_once()
    state = jobs(db)
    assert list(state.values()) == [("flaky", "failed", 1)]
    clock.advance(seconds=5)
    w.run_once()
    assert list(jobs(db).values()) == [("flaky", "dead", 2)]
    assert w.stats.dead == 1
    with db.transaction() as s:
        assert "logger offline" in s.scalar(select(JobRow)).last_error


def test_worker_permanent_error_skips_retries(db, clock):
    reg = Registry()

    @reg.register("bad")
    def bad(ctx):
        raise PermanentError("farm 9 does not exist")

    with db.transaction() as s:
        enqueue(s, "bad", now=clock(), max_attempts=5)
    Worker(db, reg, clock=clock).run_once()
    with db.transaction() as s:
        job = s.scalar(select(JobRow))
        assert job.status == "dead"
        assert job.last_error.startswith("permanent")


def test_worker_children_and_drain(db, clock):
    reg = Registry()

    @reg.register("parent")
    def parent(ctx):
        for i in range(3):
            ctx.enqueue("child", {"i": i})
        return None

    @reg.register("child")
    def child(ctx):
        return {"i": ctx.payload["i"]}

    with db.transaction() as s:
        enqueue(s, "parent", now=clock())
    w = Worker(db, reg, clock=clock)
    assert w.drain() == 4
    assert [v[1] for v in jobs(db).values()] == ["done"] * 4


def test_worker_ignores_kinds_it_cannot_handle(db, clock):
    with db.transaction() as s:
        enqueue(s, "mystery", now=clock())
    assert not Worker(db, Registry(), clock=clock).run_once()


def test_run_forever_sleeps_only_when_idle(db, clock):
    reg = Registry()
    reg.register("noop")(lambda ctx: None)
    with db.transaction() as s:
        for _ in range(3):
            enqueue(s, "noop", now=clock())
    w = Worker(db, reg, clock=clock)
    naps = []
    total = w.run_forever(stop=lambda: len(naps) >= 2, sleep=naps.append, idle_s=1.5)
    assert total == 3
    assert naps == [1.5, 1.5]


def test_counts_by_status(db):
    with db.transaction() as s:
        a = enqueue(s, "x", now=T0)
        enqueue(s, "y", now=T0)
        queue.complete(s, a, T0)
        assert queue.counts_by_status(s) == {"done": 1, "queued": 1}


def test_failure_message_keeps_traceback(db, clock):
    reg = Registry()

    @reg.register("boom")
    def boom(ctx):
        raise KeyError("station_id")

    with db.transaction() as s:
        enqueue(s, "boom", now=clock())
    Worker(db, reg, clock=clock).run_once()
    with db.transaction() as s:
        err = s.scalar(select(JobRow.last_error))
        assert "Traceback" in err
        assert "KeyError: 'station_id'" in err


@pytest.fixture
def file_db(tmp_path):
    from budline.db import Database

    database = Database(f"sqlite:///{tmp_path / 'jobs.sqlite3'}")
    database.separate_writers = True
    database.create_all()
    yield database
    database.dispose()


def test_heartbeat_extends_lease_from_outside_the_job_transaction(file_db, clock):
    db = file_db
    reg = Registry()
    seen = {}

    @reg.register("slow")
    def slow(ctx):
        clock.advance(minutes=1, seconds=30)
        seen["renewed"] = ctx.heartbeat()
        with db.transaction() as other:
            seen["locked_until"] = other.get(JobRow, ctx.job.id).locked_until
        return None

    with db.transaction() as s:
        enqueue(s, "slow", now=clock())
    Worker(db, reg, name="w1", clock=clock, lease=timedelta(minutes=2)).run_once()
    assert seen["renewed"] is True
    assert seen["locked_until"] == T0 + timedelta(minutes=3, seconds=30)


def test_heartbeat_refuses_after_losing_the_job(file_db, clock):
    db = file_db
    reg = Registry()
    seen = {}

    @reg.register("slow")
    def slow(ctx):
        with db.transaction() as other:
            other.get(JobRow, ctx.job.id).locked_by = "thief"
        seen["renewed"] = ctx.heartbeat()

    with db.transaction() as s:
        enqueue(s, "slow", now=clock())
    Worker(db, reg, name="w1", clock=clock).run_once()
    assert seen["renewed"] is False


def test_heartbeat_is_a_noop_on_sqlite(db, clock):
    reg = Registry()
    seen = {}

    @reg.register("x")
    def x(ctx):
        ctx.session.add(JobRow(kind="noise", run_at=T0))
        ctx.session.flush()
        seen["renewed"] = ctx.heartbeat()

    with db.transaction() as s:
        enqueue(s, "x", now=clock())
    Worker(db, reg, clock=clock).run_once()
    assert seen["renewed"] is True
    with db.transaction() as s:
        assert s.scalar(select(JobRow.status).where(JobRow.kind == "x")) == "done"
