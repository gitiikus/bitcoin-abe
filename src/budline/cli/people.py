from __future__ import annotations

from datetime import timedelta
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

    email = email.strip().lower()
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
    controller: Annotated[str | None, typer.Option("--controller")] = None,
    scope: Annotated[list[str] | None, typer.Option("--scope")] = None,
    days: Annotated[int | None, typer.Option("--days", min=1)] = None,
) -> None:
    """A token for a person (--user) or a device (--station or --controller, with --farm)."""
    from budline.auth import tokens

    device = [(k, v) for k, v in (("station", station), ("controller", controller)) if v]
    if (user is None) == (not device) or len(device) > 1:
        raise typer.BadParameter("give --user, or one of --station/--controller with --farm")
    with state.db.transaction() as s:
        try:
            if user is not None:
                u = s.scalar(select(UserRow).where(UserRow.email == user.strip().lower()))
                if u is None:
                    raise LookupError(f"no user {user}")
                expires = now() + timedelta(days=days) if days else None
                issued = tokens.issue(
                    s, state.settings.secret_key, label, scope or [], user_id=u.id, expires_at=expires
                )
            else:
                if farm is None:
                    raise typer.BadParameter("devices need --farm")
                kind, code = device[0]
                issued = tokens.issue_device_token(s, state.settings.secret_key, farm_by_name(s, farm).id, kind, code)
        except LookupError as exc:
            raise typer.BadParameter(str(exc.args[0])) from None
    typer.echo(issued.plaintext)
    typer.echo("store it now, it is not shown again", err=True)


@token_app.command("list")
def token_list(user: Annotated[str | None, typer.Option("--user")] = None) -> None:
    """Live tokens, newest last. Secrets are never shown again."""
    from budline.db.models import ApiTokenRow

    with state.db.transaction() as s:
        stmt = select(ApiTokenRow).where(ApiTokenRow.revoked_at.is_(None)).order_by(ApiTokenRow.created_at)
        if user:
            u = s.scalar(select(UserRow).where(UserRow.email == user.strip().lower()))
            if u is None:
                raise typer.BadParameter(f"no user {user}")
            stmt = stmt.where(ApiTokenRow.user_id == u.id)
        for t in s.scalars(stmt):
            owner = f"user {t.user_id}" if t.user_id else f"station {t.station_id}" if t.station_id else (
                f"controller {t.equipment_id}")
            expiry = t.expires_at.date().isoformat() if t.expires_at else "never"
            used = t.last_used_at.isoformat(timespec="minutes") if t.last_used_at else "never"
            typer.echo(f"{t.id:5}  {t.prefix}  {t.label:20} {owner:16} expires {expiry:10} used {used}")


@token_app.command("revoke")
def token_revoke(token_id: int) -> None:
    from budline.auth import tokens

    with state.db.transaction() as s:
        if not tokens.revoke(s, token_id, now()):
            raise typer.BadParameter(f"no live token {token_id}")
    typer.echo(f"token {token_id} revoked")


@user_app.command("passwd")
def user_passwd(email: str, password: Annotated[str, typer.Option(prompt=True, hide_input=True)]) -> None:
    """Set someone's password and sign them out everywhere."""
    from budline.auth import hash_password
    from budline.db.models import ApiTokenRow

    with state.db.transaction() as s:
        u = s.scalar(select(UserRow).where(UserRow.email == email.strip().lower()))
        if u is None:
            raise typer.BadParameter(f"no user {email}")
        try:
            u.password_hash = hash_password(password)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from None
        for t in s.scalars(select(ApiTokenRow).where(ApiTokenRow.user_id == u.id, ApiTokenRow.label == "login")):
            t.revoked_at = t.revoked_at or now()
    typer.echo(f"password set for {u.email}")
