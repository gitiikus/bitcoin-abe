from __future__ import annotations

import logging
import os
import socket
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from budline import logs
from budline.config.settings import Settings
from budline.db.models import JobRow
from budline.db.session import Database
from budline.jobs import queue
from budline.jobs.queue import Backoff

log = logging.getLogger("budline.worker")

Handler = Callable[["JobContext"], dict[str, Any] | None]


class PermanentError(Exception):
    """Raise from a handler when retrying cannot help (bad payload, missing farm)."""


@dataclass
class JobContext:
    session: Session
    job: JobRow
    now: datetime
    enqueue: Callable[..., JobRow]
    settings: Settings = field(default_factory=Settings)
    heartbeat: Callable[[], bool] = lambda: True

    @property
    def payload(self) -> dict[str, Any]:
        return self.job.payload


class Registry:
    def __init__(self) -> None:
        self._handlers: dict[str, Handler] = {}

    def register(self, kind: str) -> Callable[[Handler], Handler]:
        def deco(fn: Handler) -> Handler:
            if kind in self._handlers:
                raise ValueError(f"handler for {kind!r} already registered")
            self._handlers[kind] = fn
            return fn

        return deco

    def get(self, kind: str) -> Handler | None:
        return self._handlers.get(kind)

    def kinds(self) -> list[str]:
        return sorted(self._handlers)


@dataclass
class WorkerStats:
    ran: int = 0
    failed: int = 0
    dead: int = 0
    recovered: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)


def default_worker_name() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class Worker:
    def __init__(
        self,
        db: Database,
        registry: Registry,
        name: str | None = None,
        lease: timedelta = timedelta(minutes=2),
        backoff: Backoff | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.db = db
        self.registry = registry
        self.name = name or default_worker_name()
        self.lease = lease
        self.backoff = backoff or Backoff()
        self.clock = clock
        self.stats = WorkerStats()

    def run_once(self) -> bool:
        """Run one job if any is due. Returns False when the queue had nothing for us."""
        now = self.clock()
        with self.db.transaction() as s:
            self.stats.recovered += queue.recover_expired(s, now)
            job = queue.claim(s, self.name, now, self.lease, self.registry.kinds())
            if job is None:
                return False
            job_id = job.id
        self._execute(job_id)
        return True

    def drain(self, limit: int = 1000) -> int:
        n = 0
        while n < limit and self.run_once():
            n += 1
        return n

    def run_forever(
        self,
        stop: Callable[[], bool],
        sleep: Callable[[float], None],
        idle_s: float = 2.0,
        busy_batch: int = 50,
    ) -> int:
        """Poll until stop() says so. Sleeps only when a poll found nothing to do."""
        total = 0
        while not stop():
            ran = self.drain(limit=busy_batch)
            total += ran
            if ran == 0:
                sleep(idle_s)
        return total

    def _execute(self, job_id: int) -> None:
        now = self.clock()
        timer = logs.Timer()
        with logs.bound(logs.job_id, job_id), self.db.transaction() as s:
            job = s.get(JobRow, job_id)
            handler = self.registry.get(job.kind)
            log.info("job started", extra={"kind": job.kind, "attempt": job.attempts, "worker": self.name})

            def spawn(kind: str, payload: dict | None = None, **kw) -> JobRow:
                return queue.enqueue(s, kind, payload, now=now, **kw)

            savepoint = s.begin_nested()
            try:
                ctx = JobContext(s, job, now, spawn, self.settings, lambda: self._heartbeat(job_id))
                result = handler(ctx) if handler else None
            except Exception as exc:
                savepoint.rollback()
                self._record_failure(s, job, now, exc, timer.ms)
                return
            savepoint.commit()
            queue.complete(s, job, now, result)
            self._count(job)
            log.info("job done", extra={"kind": job.kind, "duration_ms": timer.ms})

    def _heartbeat(self, job_id: int) -> bool:
        """Push the lease out from a separate connection so other workers see it before we commit.

        Handlers that chew through big logger files call this between chunks.
        Returns False if the lease could not be renewed, in which case the job
        may already have been handed to someone else. SQLite allows one writer,
        so a second connection would just wait on our own transaction; there
        the call does nothing.
        """
        if not self.db.separate_writers:
            return True
        try:
            with self.db.transaction() as s:
                job = s.get(JobRow, job_id)
                if job is None or job.locked_by != self.name:
                    return False
                queue.extend_lease(s, job, self.clock(), self.lease)
            return True
        except Exception:
            log.warning("could not renew lease", exc_info=True)
            return False

    def _record_failure(self, session: Session, job: JobRow, now: datetime, exc: Exception, ms: float) -> None:
        permanent = isinstance(exc, PermanentError)
        if permanent:
            job.attempts = job.max_attempts
        message = f"permanent: {exc}" if permanent else "".join(traceback.format_exception(exc))
        queue.fail(session, job, now, message, self.backoff)
        self._count(job, failed=True)
        extra = {"kind": job.kind, "duration_ms": ms, "status": job.status, "error": str(exc)}
        if permanent:
            log.warning("job gave up", extra=extra)
        else:
            log.error("job failed", extra=extra, exc_info=exc)

    def _count(self, job: JobRow, failed: bool = False) -> None:
        self.stats.ran += 1
        self.stats.by_kind[job.kind] = self.stats.by_kind.get(job.kind, 0) + 1
        if failed:
            self.stats.failed += 1
            if job.status == queue.JobStatus.DEAD.value:
                self.stats.dead += 1
