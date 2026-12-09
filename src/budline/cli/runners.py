from __future__ import annotations

import signal
import time as clock
from typing import Annotated

import typer

from budline.cli.core import app, now, state


class _Stopper:
    def __init__(self) -> None:
        self.stopped = False

    def __call__(self) -> bool:
        return self.stopped

    def install(self) -> _Stopper:
        def handler(signum, frame):
            self.stopped = True

        signal.signal(signal.SIGINT, handler)
        signal.signal(signal.SIGTERM, handler)
        return self


@app.command("worker")
def worker(once: Annotated[bool, typer.Option("--once")] = False) -> None:
    from budline.alerts.channels import transports_from_settings
    from budline.alerts.sender import send_policy_from_settings
    from budline.jobs import Worker
    from budline.jobs.handlers import build_registry

    alerts = state.settings.alerts
    reg = build_registry(transports_from_settings(alerts), send_policy_from_settings(alerts))
    w = Worker(state.db, reg, settings=state.settings)
    if once:
        typer.echo(f"ran {w.drain()} jobs")
        return
    w.run_forever(_Stopper().install(), clock.sleep, idle_s=state.settings.worker.poll_seconds)


@app.command("scheduler")
def scheduler(once: Annotated[bool, typer.Option("--once")] = False) -> None:
    from budline.jobs.scheduler import Scheduler

    sched = Scheduler()
    if once:
        with state.db.transaction() as s:
            report = sched.tick(s, now())
        typer.echo("queued " + (", ".join(report.enqueued) or "nothing"))
        return
    sched.run_forever(state.db, now, clock.sleep, _Stopper().install())


@app.command("jobs")
def jobs_status() -> None:
    """Queue counts by status, oldest waiting job first."""
    from budline.jobs.queue import counts_by_status, oldest_waiting

    with state.db.transaction() as s:
        counts = counts_by_status(s)
        oldest = oldest_waiting(s)
    for status_name in ("queued", "running", "failed", "dead", "done", "cancelled"):
        typer.echo(f"{status_name:9} {counts.get(status_name, 0)}")
    if oldest is not None:
        typer.echo(f"oldest waiting: {oldest.kind} since {oldest.run_at.isoformat(timespec='minutes')}")


@app.command("serve")
def serve(host: str = "127.0.0.1", port: int = 8040) -> None:
    import uvicorn

    from budline.api.app import create_app

    uvicorn.run(create_app(state.settings, state.db), host=host, port=port)
