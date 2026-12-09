from __future__ import annotations

import signal
import time as clock
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import typer
from sqlalchemy import select

from budline.config import FarmFileError, Settings, load_farm, load_settings
from budline.db import Database, sync_farm
from budline.db import readings as repo
from budline.db.migrate import current, head, upgrade
from budline.db.models import FarmRow, UserRow

app = typer.Typer(no_args_is_help=True, add_completion=False)
db_app = typer.Typer(no_args_is_help=True, help="Schema migrations.")
farm_app = typer.Typer(no_args_is_help=True, help="Farm layout.")
user_app = typer.Typer(no_args_is_help=True, help="People and access.")
token_app = typer.Typer(no_args_is_help=True, help="API tokens.")
app.add_typer(db_app, name="db")
app.add_typer(farm_app, name="farm")
app.add_typer(user_app, name="user")
app.add_typer(token_app, name="token")

ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", envvar="BUDLINE_CONFIG", help="budline.toml")]


class _State:
    settings: Settings
    db: Database


state = _State()


@app.callback()
def _setup(config: ConfigOpt = None) -> None:
    state.settings = load_settings(config)
    problems = state.settings.check_production()
    if problems:
        for p in problems:
            typer.echo(f"config: {p}", err=True)
        raise typer.Exit(3)
    state.db = Database.from_settings(state.settings)


def now() -> datetime:
    return datetime.now(UTC)


def _farm(session, name_or_id: str) -> FarmRow:
    farm = session.get(FarmRow, int(name_or_id)) if name_or_id.isdigit() else None
    farm = farm or session.scalar(select(FarmRow).where(FarmRow.name == name_or_id))
    if farm is None:
        raise typer.BadParameter(f"no farm called {name_or_id!r}")
    return farm


@db_app.command("upgrade")
def db_upgrade(revision: str = "head") -> None:
    upgrade(state.db.engine, revision)
    typer.echo(f"database at {current(state.db.engine)}")


@db_app.command("status")
def db_status() -> None:
    cur, target = current(state.db.engine), head()
    typer.echo(f"current {cur or 'empty'}, head {target}")
    if cur != target:
        raise typer.Exit(1)


@farm_app.command("sync")
def farm_sync(path: Path, dry_run: Annotated[bool, typer.Option("--dry-run")] = False) -> None:
    try:
        farm = load_farm(path)
    except FarmFileError as exc:
        for p in exc.problems:
            typer.echo(f"  {p}", err=True)
        raise typer.Exit(2) from None
    session = state.db.session()
    try:
        report = sync_farm(session, farm, now())
        for label, items in (("created", report.created), ("updated", report.updated),
                             ("archived", report.archived), ("removed", report.removed)):
            for item in items:
                typer.echo(f"{label:9} {item}")
        if not report.changed:
            typer.echo("nothing to change")
        if dry_run:
            session.rollback()
            typer.echo("dry run, nothing saved")
        else:
            session.commit()
    finally:
        session.close()


@farm_app.command("list")
def farm_list() -> None:
    with state.db.transaction() as s:
        for f in s.scalars(select(FarmRow).order_by(FarmRow.id)):
            typer.echo(f"{f.id:4}  {f.name}  ({f.timezone})")


@app.command("import")
def import_file(farm: str, station: str, path: Path) -> None:
    """Load a logger download for one station."""
    from budline.ingest import IngestError, ingest_file
    from budline.stations.importers import read_file

    with state.db.transaction() as s:
        f = _farm(s, farm)
        st = repo.station_by_code(s, f.id, station)
        if st is None:
            raise typer.BadParameter(f"station {station!r} is not on {f.name}")
        try:
            parsed, report = ingest_file(s, st, read_file(path), ZoneInfo(f.timezone), now())
        except IngestError as exc:
            raise typer.BadParameter(str(exc)) from None
    for err in parsed.errors[:10]:
        typer.echo(f"line {err.line}: {err.message}", err=True)
    typer.echo(
        f"{report.stored} stored, {report.duplicates} already had, {report.rejected} rejected, "
        f"{report.partial} partial, {len(parsed.errors)} unreadable lines"
    )


@app.command("evaluate")
def evaluate(farm: str) -> None:
    from budline.evaluation import evaluate_farm

    with state.db.transaction() as s:
        f = _farm(s, farm)
        for a, _ in evaluate_farm(s, f.id, now(), settings=state.settings):
            temp = f"{a.canopy.temp_c:.1f}C" if a.canopy.temp_c is not None else "n/a"
            starts = ",".join(a.to_start()) or "-"
            typer.echo(f"{a.block_id:12} {a.level.label:14} canopy {temp:>7}  T10 {a.threshold.t10_c:.1f}C  "
                       f"start {starts}")


@user_app.command("add")
def user_add(
    email: str,
    name: Annotated[str, typer.Option()],
    admin: Annotated[bool, typer.Option("--admin")] = False,
    password: Annotated[str | None, typer.Option(prompt=False)] = None,
) -> None:
    from budline.auth import hash_password

    with state.db.transaction() as s:
        if s.scalar(select(UserRow).where(UserRow.email == email)) is not None:
            raise typer.BadParameter(f"{email} already exists")
        u = UserRow(email=email, name=name, is_admin=admin, password_hash=hash_password(password) if password else None)
        s.add(u)
    typer.echo(f"added {email}")


@user_app.command("grant")
def user_grant(
    email: str,
    farm: str,
    role: str,
    blocks: Annotated[list[str] | None, typer.Option("--block")] = None,
) -> None:
    from budline import membership

    with state.db.transaction() as s:
        f = _farm(s, farm)
        try:
            membership.put_member(s, f.id, email, role, blocks or [], "cli", now())
        except (LookupError, ValueError) as exc:
            raise typer.BadParameter(str(exc.args[0])) from None
    scope = ", ".join(blocks) if blocks else "all blocks"
    typer.echo(f"{email} is {role.lower()} on {f.name} ({scope})")


@user_app.command("revoke")
def user_revoke(email: str, farm: str) -> None:
    from budline import membership

    with state.db.transaction() as s:
        f = _farm(s, farm)
        try:
            membership.remove_member(s, f.id, email, "cli", now())
        except (LookupError, ValueError) as exc:
            raise typer.BadParameter(str(exc.args[0])) from None
    typer.echo(f"{email} removed from {f.name}")


@token_app.command("issue")
def token_issue(
    label: str,
    user: Annotated[str | None, typer.Option("--user")] = None,
    farm: Annotated[str | None, typer.Option("--farm")] = None,
    station: Annotated[str | None, typer.Option("--station")] = None,
    scope: Annotated[list[str] | None, typer.Option("--scope")] = None,
) -> None:
    from budline.auth import tokens

    if (user is None) == (station is None):
        raise typer.BadParameter("give either --user or --station with --farm")
    with state.db.transaction() as s:
        if user is not None:
            u = s.scalar(select(UserRow).where(UserRow.email == user))
            if u is None:
                raise typer.BadParameter(f"no user {user}")
            issued = tokens.issue(s, state.settings.secret_key, label, scope or [], user_id=u.id)
        else:
            if farm is None:
                raise typer.BadParameter("--station needs --farm")
            try:
                issued = tokens.issue_device_token(s, state.settings.secret_key, _farm(s, farm).id, "station", station)
            except LookupError as exc:
                raise typer.BadParameter(str(exc.args[0])) from None
    typer.echo(issued.plaintext)
    typer.echo("store it now, it is not shown again", err=True)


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


report_app = typer.Typer(no_args_is_help=True, help="Season reports as CSV.")
app.add_typer(report_app, name="report")


def _span(start: str | None, end: str | None, tz: ZoneInfo) -> tuple[datetime, datetime]:
    last = date.fromisoformat(end) if end else now().astimezone(tz).date()
    first = date.fromisoformat(start) if start else last - timedelta(days=30)
    return datetime.combine(first, time(0), tzinfo=tz), datetime.combine(last + timedelta(days=1), time(0), tzinfo=tz)


@report_app.command("events")
def report_events(
    farm: str,
    start: Annotated[str | None, typer.Option("--from")] = None,
    end: Annotated[str | None, typer.Option("--to")] = None,
) -> None:
    from budline.reports import events_csv, farm_events

    with state.db.transaction() as s:
        f = _farm(s, farm)
        tz = ZoneInfo(f.timezone)
        lo, hi = _span(start, end, tz)
        typer.echo(events_csv(farm_events(s, f.id, lo, hi), tz), nl=False)


@report_app.command("equipment")
def report_equipment(
    farm: str,
    start: Annotated[str | None, typer.Option("--from")] = None,
    end: Annotated[str | None, typer.Option("--to")] = None,
) -> None:
    from budline.reports import Prices, equipment_use, usage_csv

    with state.db.transaction() as s:
        f = _farm(s, farm)
        lo, hi = _span(start, end, ZoneInfo(f.timezone))
        rows = equipment_use(s, f.id, lo, hi, now())
    typer.echo(usage_csv(rows, Prices.from_settings(state.settings)), nl=False)


@app.command("offset")
def offset(
    farm: str,
    probe: str,
    reference: str,
    days: Annotated[int, typer.Option(min=3, max=90)] = 21,
) -> None:
    """Compare a temporary logger in a block with the reference station and suggest a cold offset."""
    from budline.offsets import describe, suggest_from_db

    with state.db.transaction() as s:
        f = _farm(s, farm)
        try:
            found = suggest_from_db(s, f, probe, reference, now(), days)
        except LookupError as exc:
            raise typer.BadParameter(str(exc.args[0])) from None
    if found is None:
        typer.echo("not enough calm night readings from both stations yet")
        raise typer.Exit(1)
    typer.echo(describe(found))


@app.command("calibrate")
def calibrate(
    farm: str,
    station: str,
    field: str,
    offset: float,
    note: Annotated[str | None, typer.Option()] = None,
) -> None:
    """Record a sensor offset for a station from now on, e.g. after a shield or sensor swap."""
    from budline import calibration

    with state.db.transaction() as s:
        st = repo.station_by_code(s, _farm(s, farm).id, station)
        if st is None:
            raise typer.BadParameter(f"no station {station!r}")
        try:
            calibration.set_offset(s, st, field, offset, now(), "cli", note)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from None
    typer.echo(f"{station} {field} offset {offset:+g} from now on")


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


def main() -> None:
    app()
