from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import typer

from budline import reports
from budline.cli.core import app, farm_by_name, now, state

report_app = typer.Typer(no_args_is_help=True, help="Season reports as CSV.")
app.add_typer(report_app, name="report")

FromOpt = Annotated[str | None, typer.Option("--from", help="first local day, YYYY-MM-DD")]
ToOpt = Annotated[str | None, typer.Option("--to", help="last local day, YYYY-MM-DD")]


def _span(start: str | None, end: str | None, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """Whole local days from start through end; the last 30 days by default."""
    try:
        last = date.fromisoformat(end) if end else now().astimezone(tz).date()
        first = date.fromisoformat(start) if start else last - timedelta(days=30)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    if first > last:
        raise typer.BadParameter("--from is after --to")
    return datetime.combine(first, time(0), tzinfo=tz), datetime.combine(last + timedelta(days=1), time(0), tzinfo=tz)


def _prices() -> reports.Prices:
    return reports.Prices.from_settings(state.settings)


@report_app.command("events")
def report_events(farm: str, start: FromOpt = None, end: ToOpt = None) -> None:
    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        tz = ZoneInfo(f.timezone)
        typer.echo(reports.events_csv(reports.farm_events(s, f.id, *_span(start, end, tz)), tz), nl=False)


@report_app.command("equipment")
def report_equipment(farm: str, start: FromOpt = None, end: ToOpt = None) -> None:
    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        rows = reports.equipment_use(s, f.id, *_span(start, end, ZoneInfo(f.timezone)), now())
    typer.echo(reports.usage_csv(rows, _prices()), nl=False)


@report_app.command("damage")
def report_damage(farm: str) -> None:
    """Bud cutting results next to what the tables predicted for that night."""
    from budline.damage import farm_comparisons

    with state.db.transaction() as s:
        rows = farm_comparisons(s, farm_by_name(s, farm).id)
    typer.echo(reports.damage_csv(rows), nl=False)


@report_app.command("seasons")
def report_seasons(farm: str, season: Annotated[list[int] | None, typer.Option("--season")] = None) -> None:
    """Frost days, first and last frosts, chill and degree days per station per season, from the daily rollups."""
    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        rows = reports.farm_seasons(s, f.id, sorted(set(season or [now().year - 1, now().year])), f.lat)
    typer.echo(reports.seasons_csv(rows), nl=False)


@report_app.command("claim")
def report_claim(
    farm: str,
    start: FromOpt = None,
    end: ToOpt = None,
    out: Annotated[Path | None, typer.Option("--out", help="zip file to write; a name is made up if left out")] = None,
) -> None:
    """Bundle events, coldest nights, equipment hours, bud cuttings and sensor records for an insurer."""
    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        pkg = reports.build_claim(s, f.id, *_span(start, end, ZoneInfo(f.timezone)), now())
    target = out or Path(reports.claim_filename(pkg))
    target.write_bytes(reports.claim_zip(pkg, _prices()))
    summary = reports.claim_summary(pkg)
    typer.echo(f"{target}: {len(pkg.events)} frost events over {len(summary['blocks'])} blocks, "
               f"{len(pkg.damage)} cutting nights")
