from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from budline.db.models import JobRow


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    DEAD = "dead"
    CANCELLED = "cancelled"


ACTIVE = (JobStatus.QUEUED.value, JobStatus.RUNNING.value, JobStatus.FAILED.value)


@dataclass(frozen=True, slots=True)
class Backoff:
    base: timedelta = timedelta(seconds=15)
    factor: float = 2.0
    cap: timedelta = timedelta(minutes=10)

    def delay(self, attempt: int) -> timedelta:
        seconds = self.base.total_seconds() * self.factor ** max(attempt - 1, 0)
        return min(timedelta(seconds=seconds), self.cap)


def enqueue(
    session: Session,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    now: datetime,
    run_at: datetime | None = None,
    priority: int = 100,
    max_attempts: int = 5,
    dedupe_key: str | None = None,
) -> JobRow:
    """Queue a job. With a dedupe_key, an existing active job with the same key is returned instead."""
    if dedupe_key is not None:
        existing = session.scalar(
            select(JobRow).where(JobRow.dedupe_key == dedupe_key, JobRow.status.in_(ACTIVE)).limit(1)
        )
        if existing is not None:
            return existing
    job = JobRow(
        kind=kind,
        payload=payload or {},
        status=JobStatus.QUEUED.value,
        priority=priority,
        run_at=run_at or now,
        max_attempts=max_attempts,
        dedupe_key=dedupe_key,
    )
    session.add(job)
    session.flush()
    return job


def claim(session: Session, worker: str, now: datetime, lease: timedelta, kinds: list[str] | None = None):
    """Take the next runnable job. Safe across processes: the update only wins if nobody else got there first."""
    if kinds is not None and not kinds:
        return None
    runnable = and_(
        JobRow.status.in_((JobStatus.QUEUED.value, JobStatus.FAILED.value)),
        JobRow.run_at <= now,
    )
    for _ in range(5):
        stmt = select(JobRow.id).where(runnable).order_by(JobRow.priority, JobRow.run_at, JobRow.id).limit(1)
        if kinds is not None:
            stmt = stmt.where(JobRow.kind.in_(kinds))
        job_id = session.scalar(stmt)
        if job_id is None:
            return None
        won = session.execute(
            update(JobRow)
            .where(JobRow.id == job_id, runnable)
            .values(
                status=JobStatus.RUNNING.value,
                locked_by=worker,
                locked_until=now + lease,
                attempts=JobRow.attempts + 1,
            )
            .execution_options(synchronize_session=False)
        ).rowcount
        session.flush()
        if won:
            job = session.get(JobRow, job_id)
            session.refresh(job)
            return job
    return None


def complete(session: Session, job: JobRow, now: datetime, result: dict[str, Any] | None = None) -> None:
    job.status = JobStatus.DONE.value
    job.result = result
    job.finished_at = now
    job.locked_by = None
    job.locked_until = None
    job.last_error = None
    session.flush()


def fail(session: Session, job: JobRow, now: datetime, error: str, backoff: Backoff | None = None) -> None:
    backoff = backoff or Backoff()
    job.last_error = error[-4000:]
    job.locked_by = None
    job.locked_until = None
    if job.attempts >= job.max_attempts:
        job.status = JobStatus.DEAD.value
        job.finished_at = now
    else:
        job.status = JobStatus.FAILED.value
        job.run_at = now + backoff.delay(job.attempts)
    session.flush()


def cancel(session: Session, job_id: int, now: datetime) -> bool:
    job = session.get(JobRow, job_id)
    if job is None or job.status not in (JobStatus.QUEUED.value, JobStatus.FAILED.value):
        return False
    job.status = JobStatus.CANCELLED.value
    job.finished_at = now
    session.flush()
    return True


def recover_expired(session: Session, now: datetime) -> int:
    """Requeue jobs whose worker vanished. The attempt they burned still counts."""
    stale = session.scalars(
        select(JobRow).where(
            JobRow.status == JobStatus.RUNNING.value,
            or_(JobRow.locked_until.is_(None), JobRow.locked_until < now),
        )
    ).all()
    for job in stale:
        job.locked_by = None
        job.locked_until = None
        if job.attempts >= job.max_attempts:
            job.status = JobStatus.DEAD.value
            job.finished_at = now
            job.last_error = "lease expired on final attempt"
        else:
            job.status = JobStatus.QUEUED.value
            job.run_at = now
    session.flush()
    return len(stale)


def extend_lease(session: Session, job: JobRow, now: datetime, lease: timedelta) -> None:
    job.locked_until = now + lease
    session.flush()


def purge_finished(session: Session, older_than: datetime) -> int:
    result = session.execute(
        delete(JobRow)
        .where(
            JobRow.status.in_((JobStatus.DONE.value, JobStatus.CANCELLED.value)),
            JobRow.finished_at < older_than,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


def counts_by_status(session: Session) -> dict[str, int]:
    return dict(session.execute(select(JobRow.status, func.count()).group_by(JobRow.status)).all())


def oldest_waiting(session: Session) -> JobRow | None:
    return session.scalar(
        select(JobRow)
        .where(JobRow.status.in_((JobStatus.QUEUED.value, JobStatus.FAILED.value)))
        .order_by(JobRow.run_at)
        .limit(1)
    )
