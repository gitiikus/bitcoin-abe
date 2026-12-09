from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import select

from budline.config import Settings, load_settings
from budline.db import Database
from budline.db.models import FarmRow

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


def farm_by_name(session, name_or_id: str) -> FarmRow:
    farm = session.get(FarmRow, int(name_or_id)) if name_or_id.isdigit() else None
    farm = farm or session.scalar(select(FarmRow).where(FarmRow.name == name_or_id))
    if farm is None:
        raise typer.BadParameter(f"no farm called {name_or_id!r}")
    return farm
