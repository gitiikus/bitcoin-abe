from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import select

from budline.cli.core import db_app, farm_app, now, state
from budline.config import FarmFileError, load_farm
from budline.config.farm_file import review
from budline.db import sync_farm
from budline.db.migrate import current, head, upgrade
from budline.db.models import FarmRow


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
        for finding in review(farm):
            if finding.severity == "warn":
                typer.echo(f"check {finding}", err=True)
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


@farm_app.command("check")
def farm_check(path: Path, strict: Annotated[bool, typer.Option("--strict", help="fail on warnings")] = False) -> None:
    """Load a farm file and point out things that are allowed but probably wrong."""
    try:
        farm = load_farm(path)
    except FarmFileError as exc:
        for p in exc.problems:
            typer.echo(f"error {p}", err=True)
        raise typer.Exit(2) from None
    findings = review(farm)
    for f in findings:
        typer.echo(str(f))
    warns = sum(1 for f in findings if f.severity == "warn")
    typer.echo(f"{len(farm.blocks)} blocks, {len(farm.stations)} stations, {warns} warnings")
    if strict and warns:
        raise typer.Exit(1)
