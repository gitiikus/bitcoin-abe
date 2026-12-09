from __future__ import annotations

import logging
import signal
import time as clock
from collections.abc import Callable
from typing import Annotated

import typer

from budline import logs
from budline.cli.core import app, now, state

log = logging.getLogger("budline.cli")
OnceOpt = Annotated[bool, typer.Option("--once", help="do one pass and exit")]


def stop_on_signals() -> Callable[[], bool]:
    """A stop() for the run loops that turns true on SIGINT or SIGTERM."""
    stopped = []

    def handler(signum, frame):
        log.info("stopping", extra={"signal": signal.Signals(signum).name})
        stopped.append(signum)

    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)
    return lambda: bool(stopped)


@app.command("worker")
def worker(once: OnceOpt = False) -> None:
    from budline.alerts.channels import transports_from_settings
    from budline.alerts.sender import send_policy_from_settings
    from budline.jobs import Worker
    from budline.jobs.handlers import build_registry

    logs.configure(state.settings)
    alerts = state.settings.alerts
    reg = build_registry(transports_from_settings(alerts), send_policy_from_settings(alerts))
    w = Worker(state.db, reg, settings=state.settings)
    if once:
        typer.echo(f"ran {w.drain()} jobs")
        return
    log.info("worker up", extra={"worker": w.name, "kinds": len(reg.kinds())})
    w.run_forever(stop_on_signals(), clock.sleep, idle_s=state.settings.worker.poll_seconds)


@app.command("scheduler")
def scheduler(once: OnceOpt = False) -> None:
    from budline.jobs.scheduler import Scheduler

    logs.configure(state.settings)
    sched = Scheduler()
    if once:
        with state.db.transaction() as s:
            report = sched.tick(s, now())
        typer.echo("queued " + (", ".join(report.enqueued) or "nothing"))
        return
    log.info("scheduler up", extra={"tasks": len(sched.tasks)})
    sched.run_forever(state.db, now, clock.sleep, stop_on_signals())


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

    logs.configure(state.settings)
    uvicorn.run(create_app(state.settings, state.db), host=host, port=port, access_log=False, log_config=None)
