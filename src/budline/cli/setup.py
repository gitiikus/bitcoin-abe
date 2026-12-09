from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import select

from budline.cli.core import db_app, farm_app, now, state
from budline.config import FarmFileError, load_farm
from budline.config.farm_file import review
from budline.db import plan_sync, sync_farm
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


def _load_or_exit(path: Path):
    try:
        return load_farm(path)
    except FarmFileError as exc:
        for p in exc.problems:
            typer.echo(f"  {p}", err=True)
        raise typer.Exit(2) from None


def _print_plan(plan) -> None:
    for change in plan.changes:
        typer.echo(change.describe())
    if not plan.changed:
        typer.echo("nothing to change")


@farm_app.command("sync")
def farm_sync(path: Path, dry_run: Annotated[bool, typer.Option("--dry-run", help="same as farm diff")] = False):
    farm = _load_or_exit(path)
    with state.db.transaction() as s:
        if dry_run:
            _print_plan(plan_sync(s, farm, now()))
            typer.echo("dry run, nothing saved")
        else:
            report = sync_farm(s, farm, now())
            for label, items in (("created", report.created), ("updated", report.updated),
                                 ("archived", report.archived), ("removed", report.removed)):
                for item in items:
                    typer.echo(f"{label:9} {item}")
            if not report.changed:
                typer.echo("nothing to change")
    for finding in review(farm):
        if finding.severity == "warn":
            typer.echo(f"check {finding}", err=True)


@farm_app.command("diff")
def farm_diff(path: Path) -> None:
    """What farm sync would change for this file, field by field, without saving anything."""
    farm = _load_or_exit(path)
    with state.db.transaction() as s:
        plan = plan_sync(s, farm, now())
    _print_plan(plan)
    if plan.changed:
        raise typer.Exit(1)


@farm_app.command("export")
def farm_export(
    farm: str,
    out: Annotated[Path | None, typer.Option("--out")] = None,
    like: Annotated[Path | None, typer.Option("--like", help="farm file to copy pump specs from")] = None,
) -> None:
    """Write the farm as the database knows it back out as a farm file."""
    from budline.cli.core import farm_by_name
    from budline.config.farm_file.export import export_farm

    water = list(_load_or_exit(like).water.values()) if like else []
    with state.db.transaction() as s:
        text = export_farm(s, farm_by_name(s, farm).id, water)
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.write_text(text)
        typer.echo(f"wrote {out}")


@farm_app.command("list")
def farm_list() -> None:
    with state.db.transaction() as s:
        for f in s.scalars(select(FarmRow).order_by(FarmRow.id)):
            typer.echo(f"{f.id:4}  {f.name}  ({f.timezone})")


@farm_app.command("rules")
def farm_rules(path: Path) -> None:
    """Print the rules each machine will actually run under once farm defaults and its own table are layered."""
    from budline.equipment import codec
    from budline.equipment import rules as rules_mod

    try:
        farm = load_farm(path)
    except FarmFileError as exc:
        for p in exc.problems:
            typer.echo(f"error {p}", err=True)
        raise typer.Exit(2) from None
    for code, b in sorted(farm.blocks.items()):
        for item in (*b.wind_machines, *b.sprinkler_zones, *b.heaters):
            kind = codec.kind_of(item)
            effective = rules_mod.to_dict(item.rules or rules_mod.BY_KIND[kind]())
            tag = "tuned" if item.rules is not None else "default"
            pairs = ", ".join(f"{k}={v:g}" for k, v in effective.items())
            typer.echo(f"{code}/{codec.code_of(item)} ({kind}, {tag}): {pairs}")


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
