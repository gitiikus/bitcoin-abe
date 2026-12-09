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
    ) -> None:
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

    def _execute(self, job_id: int) -> None:
        now = self.clock()
        with self.db.transaction() as s:
            job = s.get(JobRow, job_id)
            handler = self.registry.get(job.kind)

            def spawn(kind: str, payload: dict | None = None, **kw) -> JobRow:
                return queue.enqueue(s, kind, payload, now=now, **kw)

            ctx = JobContext(s, job, now, spawn)
            savepoint = s.begin_nested()
            try:
                result = handler(ctx) if handler else None
                savepoint.commit()
            except PermanentError as exc:
                savepoint.rollback()
                job.attempts = job.max_attempts
                queue.fail(s, job, now, f"permanent: {exc}", self.backoff)
                self._count(job, failed=True)
                log.warning("job %s %s gave up: %s", job.id, job.kind, exc)
                return
            except Exception:
                savepoint.rollback()
                queue.fail(s, job, now, traceback.format_exc(), self.backoff)
                self._count(job, failed=True)
                log.exception("job %s %s failed", job.id, job.kind)
                return
            queue.complete(s, job, now, result)
            self._count(job)

    def _count(self, job: JobRow, failed: bool = False) -> None:
        self.stats.ran += 1
        self.stats.by_kind[job.kind] = self.stats.by_kind.get(job.kind, 0) + 1
        if failed:
            self.stats.failed += 1
            if job.status == queue.JobStatus.DEAD.value:
                self.stats.dead += 1
