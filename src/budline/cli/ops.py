from __future__ import annotations

from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import typer

from budline.cli.core import app, farm_by_name, now, state
from budline.db import readings as repo
from budline.evaluation import evaluate_farm


@app.command("import")
def import_file(farm: str, station: str, path: Path) -> None:
    """Load a logger download for one station."""
    from budline.ingest import IngestError, ingest_file
    from budline.stations.importers import read_file

    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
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

    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        for a, _ in evaluate_farm(s, f.id, now(), settings=state.settings):
            temp = f"{a.canopy.temp_c:.1f}C" if a.canopy.temp_c is not None else "n/a"
            starts = ",".join(a.to_start()) or "-"
            typer.echo(f"{a.block_id:12} {a.level.label:14} canopy {temp:>7}  T10 {a.threshold.t10_c:.1f}C  "
                       f"start {starts}")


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
        f = farm_by_name(s, farm)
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
        st = repo.station_by_code(s, farm_by_name(s, farm).id, station)
        if st is None:
            raise typer.BadParameter(f"no station {station!r}")
        try:
            calibration.set_offset(s, st, field, offset, now(), "cli", note)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from None
    typer.echo(f"{station} {field} offset {offset:+g} from now on")


@app.command("backfill")
def backfill_cmd(farm: str, station: str, paths: list[Path], queue: Annotated[bool, typer.Option("--queue")] = False):
    """Load past seasons. --queue hands each file to the worker instead of loading here."""
    from budline.ingest import IngestError, backfill, parse_file
    from budline.jobs import enqueue
    from budline.jobs.handlers import BACKFILL
    from budline.rollups import rollup_station
    from budline.stations.importers import read_file

    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        st = repo.station_by_code(s, f.id, station)
        if st is None:
            raise typer.BadParameter(f"station {station!r} is not on {f.name}")
        tz = ZoneInfo(f.timezone)
        for path in paths:
            if queue:
                job = enqueue(s, BACKFILL, {"farm_id": f.id, "station": station, "path": str(path.resolve())},
                              now=now(), priority=200)
                typer.echo(f"{path.name}: queued as job {job.id}")
                continue
            try:
                parsed, _ = parse_file(st, read_file(path), tz)
            except IngestError as exc:
                raise typer.BadParameter(str(exc)) from None
            done = backfill(s, st, parsed.readings, tz, now())
            if done.days:
                rollup_station(s, st, tz, min(done.days), max(done.days))
            typer.echo(f"{path.name}: {done.totals.stored} stored over {len(done.days)} days, "
                       f"{done.totals.duplicates} already had, {done.totals.rejected} rejected")


@app.command("phenology")
def phenology(farm: str, block: str) -> None:
    """Compare the degree-day model with what scouts actually found in a block."""
    from budline import operations
    from budline.stage_check import check_block

    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        try:
            result = check_block(s, operations.block_row(s, f.id, block))
        except LookupError as exc:
            raise typer.BadParameter(str(exc.args[0])) from None
    for m in result.misses:
        model = m.modelled or "no data"
        off = "" if m.stages_off is None else f" ({m.stages_off:+d})"
        typer.echo(f"{m.observed_on}  scouted {m.scouted:18} model {model}{off}")
    typer.echo(result.verdict)
