from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

import typer

from budline.cli.core import app, farm_by_name, now, state

report_app = typer.Typer(no_args_is_help=True, help="Season reports as CSV.")
app.add_typer(report_app, name="report")


def _span(start: str | None, end: str | None, tz: ZoneInfo) -> tuple[datetime, datetime]:
    last = date.fromisoformat(end) if end else now().astimezone(tz).date()
    first = date.fromisoformat(start) if start else last - timedelta(days=30)
    return datetime.combine(first, time(0), tzinfo=tz), datetime.combine(last + timedelta(days=1), time(0), tzinfo=tz)


FromOpt = Annotated[str | None, typer.Option("--from")]
ToOpt = Annotated[str | None, typer.Option("--to")]


@report_app.command("events")
def report_events(farm: str, start: FromOpt = None, end: ToOpt = None) -> None:
    from budline.reports import events_csv, farm_events

    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        tz = ZoneInfo(f.timezone)
        typer.echo(events_csv(farm_events(s, f.id, *_span(start, end, tz)), tz), nl=False)


@report_app.command("equipment")
def report_equipment(farm: str, start: FromOpt = None, end: ToOpt = None) -> None:
    from budline.reports import Prices, equipment_use, usage_csv

    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        rows = equipment_use(s, f.id, *_span(start, end, ZoneInfo(f.timezone)), now())
    typer.echo(usage_csv(rows, Prices.from_settings(state.settings)), nl=False)


@report_app.command("damage")
def report_damage(farm: str) -> None:
    """Bud cutting results next to what the tables predicted for that night."""
    from budline.damage import farm_comparisons
    from budline.reports import damage_csv

    with state.db.transaction() as s:
        rows = farm_comparisons(s, farm_by_name(s, farm).id)
    typer.echo(damage_csv(rows), nl=False)


@report_app.command("seasons")
def report_seasons(farm: str, season: Annotated[list[int] | None, typer.Option("--season")] = None) -> None:
    """Frost days, first and last frosts, chill and degree days per station per season, from the daily rollups."""
    from budline.reports import farm_seasons, seasons_csv

    with state.db.transaction() as s:
        f = farm_by_name(s, farm)
        years = sorted(set(season or [now().year - 1, now().year]))
        rows = farm_seasons(s, f.id, years, f.lat)
    typer.echo(seasons_csv(rows), nl=False)
