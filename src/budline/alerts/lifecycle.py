from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline import audit
from budline.alerts.messages import Formatter, alert_text, webhook_body
from budline.db.models import AlertRow, ContactRow, DeliveryRow
from budline.engine import RiskLevel

OPEN_AT = RiskLevel.WARNING
CALM_BELOW = RiskLevel.WATCH


class AlertKind(StrEnum):
    FROST = "frost"
    STATION = "station"
    EQUIPMENT = "equipment"
    SUPPLY = "supply"


class Change(StrEnum):
    OPENED = "opened"
    ESCALATED = "escalated"
    EASED = "eased"
    RESOLVED = "resolved"
    UNCHANGED = "unchanged"


@dataclass(frozen=True, slots=True)
class Signal:
    """One thing worth alerting on, keyed by subject so repeats update rather than duplicate."""

    subject: str
    kind: AlertKind
    level: RiskLevel
    summary: str
    block: str | None = None
    facts: dict = field(default_factory=dict)


@dataclass
class AlertPolicy:
    open_at: RiskLevel = OPEN_AT
    calm_below: RiskLevel = CALM_BELOW
    resolve_after: timedelta = timedelta(minutes=30)
    escalate_after: timedelta = timedelta(minutes=10)


@dataclass
class Outcome:
    alert: AlertRow
    change: Change
    queued: list[DeliveryRow] = field(default_factory=list)


def open_alerts(session: Session, farm_id: int) -> dict[str, AlertRow]:
    rows = session.scalars(select(AlertRow).where(AlertRow.farm_id == farm_id, AlertRow.resolved_at.is_(None)))
    return {r.subject: r for r in rows}


def apply_signal(
    session: Session,
    farm_id: int,
    sig: Signal,
    now: datetime,
    policy: AlertPolicy,
    existing: AlertRow | None,
) -> Outcome | None:
    if existing is None:
        if sig.level < policy.open_at:
            return None
        row = AlertRow(
            farm_id=farm_id,
            subject=sig.subject,
            kind=sig.kind.value,
            level=int(sig.level),
            peak_level=int(sig.level),
            opened_at=now,
            updated_at=now,
            summary=sig.summary,
            facts=sig.facts,
        )
        session.add(row)
        session.flush()
        out = Outcome(row, Change.OPENED)
        out.queued = notify(session, row, sig, now, tier=1)
        return out

    previous = existing.level
    existing.updated_at = now
    existing.summary = sig.summary
    if sig.facts:
        existing.facts = sig.facts
    if sig.level < policy.calm_below:
        existing.calm_since = existing.calm_since or now
        if now - existing.calm_since >= policy.resolve_after:
            existing.resolved_at = now
            existing.level = int(sig.level)
            out = Outcome(existing, Change.RESOLVED)
            out.queued = notify(session, existing, sig, now, tier=existing.tier_notified or 1, resolved=True)
            return out
    else:
        existing.calm_since = None
    existing.level = int(sig.level)
    if sig.level > previous:
        existing.peak_level = max(existing.peak_level, int(sig.level))
        existing.acknowledged_at = None
        existing.acknowledged_by = None
        out = Outcome(existing, Change.ESCALATED)
        out.queued = notify(session, existing, sig, now, tier=max(existing.tier_notified, 1))
        return out
    if sig.level < previous:
        return Outcome(existing, Change.EASED)
    return Outcome(existing, Change.UNCHANGED)


def reconcile(
    session: Session,
    farm_id: int,
    signals: Iterable[Signal],
    now: datetime,
    policy: AlertPolicy | None = None,
    kinds: Iterable[AlertKind] | None = None,
) -> list[Outcome]:
    """Bring open alerts in line with the latest signals.

    Subjects with an open alert but no signal this round are treated as calm:
    a block that stopped reporting risk should wind down, not stay open
    forever. kinds limits that to the alert kinds the caller is responsible for.
    """
    policy = policy or AlertPolicy()
    current = open_alerts(session, farm_id)
    owned = {k.value for k in kinds} if kinds is not None else None
    seen: set[str] = set()
    out: list[Outcome] = []
    for sig in signals:
        seen.add(sig.subject)
        o = apply_signal(session, farm_id, sig, now, policy, current.get(sig.subject))
        if o is not None:
            out.append(o)
    for subject, row in current.items():
        if subject in seen or (owned is not None and row.kind not in owned):
            continue
        calm = Signal(subject, AlertKind(row.kind), RiskLevel.CLEAR, "no longer reported")
        o = apply_signal(session, farm_id, calm, now, policy, row)
        if o is not None:
            out.append(o)
    session.flush()
    return out


def acknowledge(session: Session, alert_id: int, who: str, now: datetime) -> AlertRow:
    row = session.get(AlertRow, alert_id)
    if row is None:
        raise LookupError(f"alert {alert_id} not found")
    if row.resolved_at is None and row.acknowledged_at is None:
        row.acknowledged_at = now
        row.acknowledged_by = who
        audit.record(session, now, who, "alert.ack", row.subject, row.farm_id, alert_id=row.id, level=row.level)
        for d in row.deliveries:
            if d.status == "pending":
                d.status = "skipped"
        session.flush()
    return row


def contacts_for(session: Session, farm_id: int, tier: int, level: int, block: str | None) -> list[ContactRow]:
    rows = session.scalars(
        select(ContactRow)
        .where(ContactRow.farm_id == farm_id, ContactRow.active.is_(True), ContactRow.tier == tier)
        .order_by(ContactRow.id)
    )
    out = []
    for c in rows:
        if level < c.min_level:
            continue
        if block is not None and c.blocks and block not in c.blocks:
            continue
        out.append(c)
    return out


CHANNELS = (("sms", "phone"), ("email", "email"), ("webhook", "webhook_url"))


def _body(alert: AlertRow, channel: str, contact: ContactRow, facts: dict, resolved: bool) -> str:
    if channel == "webhook":
        return webhook_body(alert.id, alert.subject, alert.kind, alert.level, facts, resolved)
    fmt = Formatter(contact.units or "C")
    return alert_text(alert.id, alert.subject, alert.level, alert.kind, facts, resolved, fmt, contact.language)


def notify(
    session: Session,
    alert: AlertRow,
    sig: Signal,
    now: datetime,
    tier: int,
    resolved: bool = False,
) -> list[DeliveryRow]:
    facts = sig.facts or alert.facts or {}
    queued = []
    for c in contacts_for(session, alert.farm_id, tier, alert.peak_level if resolved else alert.level, sig.block):
        for channel, attr in CHANNELS:
            address = getattr(c, attr)
            if not address:
                continue
            d = DeliveryRow(
                alert=alert,
                farm_id=alert.farm_id,
                contact_id=c.id,
                channel=channel,
                address=address,
                body=_body(alert, channel, c, facts, resolved),
                next_attempt_at=now,
                created_at=now,
            )
            session.add(d)
            queued.append(d)
    alert.tier_notified = max(alert.tier_notified, tier)
    return queued


def due_escalations(session: Session, farm_id: int, now: datetime, policy: AlertPolicy | None = None) -> list[Outcome]:
    """Unacknowledged alerts that sat too long at their tier go up one tier."""
    policy = policy or AlertPolicy()
    out = []
    for row in open_alerts(session, farm_id).values():
        if row.acknowledged_at is not None or row.level < policy.open_at:
            continue
        last_sent = max((d.created_at for d in row.deliveries), default=row.opened_at)
        if now - last_sent < policy.escalate_after:
            continue
        next_tier = row.tier_notified + 1
        sig = Signal(row.subject, AlertKind(row.kind), RiskLevel(row.level), row.summary, facts=row.facts or {})
        queued = notify(session, row, sig, now, next_tier)
        if queued:
            out.append(Outcome(row, Change.ESCALATED, queued))
    session.flush()
    return out
