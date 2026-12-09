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


@app.command("plan")
def plan(farm: str) -> None:
    """What tonight looks like: blocks at risk, when to be ready, and whether fuel and water hold out."""
    from budline.planning import plan_night

    with state.db.transaction() as s:
        p = plan_night(s, farm_by_name(s, farm).id, now())
    typer.echo(f"{p.farm}, night of {p.night.evening}")
    for b in p.blocks:
        if not b.at_risk:
            low = "no projection" if b.projected_low_c is None else f"low {b.projected_low_c:.1f}C"
            typer.echo(f"  {b.block:10} ok ({low}, T10 {b.t10_c:.1f}C)")
            continue
        when = b.start_by.astimezone(ZoneInfo("UTC")).strftime("%H:%MZ") if b.start_by else "?"
        typer.echo(f"  {b.block:10} AT RISK low {b.projected_low_c:.1f}C vs T10 {b.t10_c:.1f}C, ready by {when}, "
                   f"{b.hours:g} h: {', '.join(b.equipment) or 'no equipment'}")
    for sc in p.supplies:
        flag = f" SHORT by {sc.short_by:.0f}" if sc.short_by else ""
        typer.echo(f"  {sc.supply}: need {sc.needed:.0f} {sc.unit}, have {sc.on_hand:.0f}{flag}")


@app.command("replay")
def replay(
    farm: str,
    night: str,
    step: Annotated[int, typer.Option(min=2, max=60, help="minutes between steps")] = 10,
    block: Annotated[list[str] | None, typer.Option("--block")] = None,
    every: Annotated[int, typer.Option(min=1, help="print every nth step plus any change")] = 6,
) -> None:
    """Rerun a stored night through the engine and compare with what the crew did."""
    from datetime import date, timedelta

    from budline.replay import replay_night, timeline_rows

    try:
        evening = date.fromisoformat(night)
    except ValueError:
        raise typer.BadParameter("night is the evening date, YYYY-MM-DD") from None
    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        try:
            result = replay_night(s, f.id, evening, timedelta(minutes=step), blocks=block)
        except LookupError as exc:
            raise typer.BadParameter(str(exc.args[0])) from None
    tz = ZoneInfo(f.timezone)
    typer.echo(f"{result.farm}, night of {result.night.evening}")
    for code, rep in result.blocks.items():
        typer.echo(f"{code}  peak {rep.peak.label}")
        for st in timeline_rows(rep, every):
            canopy = "  n/a" if st.canopy_c is None else f"{st.canopy_c:5.1f}"
            change = " ".join([*(f"+{e}" for e in st.starts), *(f"-{e}" for e in st.stops)])
            typer.echo(f"  {st.at.astimezone(tz):%H:%M} {canopy}C {st.level.label:13} {change}".rstrip())
        for c in rep.comparisons:
            typer.echo(f"  {c.equipment}: engine {c.engine_hours:g}h, crew {c.actual_hours:g}h, {c.verdict}")
