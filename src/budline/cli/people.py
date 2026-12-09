from __future__ import annotations

from typing import Annotated

import typer
from sqlalchemy import select

from budline.cli.core import farm_by_name, now, state, token_app, user_app
from budline.db.models import UserRow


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
        f = farm_by_name(s, farm)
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
        f = farm_by_name(s, farm)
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
                farm_id = farm_by_name(s, farm).id
                issued = tokens.issue_device_token(s, state.settings.secret_key, farm_id, "station", station)
            except LookupError as exc:
                raise typer.BadParameter(str(exc.args[0])) from None
    typer.echo(issued.plaintext)
    typer.echo("store it now, it is not shown again", err=True)
