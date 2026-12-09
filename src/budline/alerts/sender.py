from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from budline.alerts.channels import DeliveryFailed, Transport
from budline.alerts.lifecycle import acknowledge
from budline.db.models import AlertRow, ContactRow, DeliveryRow, FarmRow
from budline.engine import RiskLevel

log = logging.getLogger("budline.alerts.sender")


@dataclass(frozen=True, slots=True)
class QuietHours:
    start: time
    end: time
    bypass_from: RiskLevel = RiskLevel.CRITICAL

    def contains(self, local: datetime) -> bool:
        t = local.time()
        if self.start <= self.end:
            return self.start <= t < self.end
        return t >= self.start or t < self.end

    def ends_after(self, local: datetime) -> datetime:
        end = local.replace(hour=self.end.hour, minute=self.end.minute, second=0, microsecond=0)
        if end <= local:
            end += timedelta(days=1)
        return end


@dataclass
class SendPolicy:
    max_attempts: int = 4
    retry_after: timedelta = timedelta(minutes=1)
    per_address_window: timedelta = timedelta(minutes=10)
    per_address_limit: int = 6
    quiet: QuietHours | None = None


def send_policy_from_settings(alert_settings) -> SendPolicy:
    quiet = None
    if alert_settings.quiet_start is not None:
        quiet = QuietHours(
            alert_settings.quiet_start, alert_settings.quiet_end, RiskLevel(alert_settings.quiet_bypass_level)
        )
    return SendPolicy(
        max_attempts=alert_settings.max_send_attempts,
        per_address_limit=alert_settings.per_address_limit,
        quiet=quiet,
    )


@dataclass
class SendReport:
    sent: int = 0
    failed: int = 0
    deferred: int = 0
    gave_up: int = 0
    no_transport: int = 0


def _recent_to(session: Session, address: str, since: datetime) -> int:
    return session.scalar(
        select(func.count()).select_from(DeliveryRow).where(
            DeliveryRow.address == address, DeliveryRow.status == "sent", DeliveryRow.sent_at >= since
        )
    )


@dataclass
class _Due:
    """What the send loop needs to know about one pending delivery, alert or not."""

    delivery: DeliveryRow
    farm_id: int
    subject: str
    level: int | None
    skip: bool

    @classmethod
    def of(cls, d: DeliveryRow) -> _Due:
        alert: AlertRow | None = d.alert
        if alert is None:
            return cls(d, d.farm_id, d.subject or d.kind, None, False)
        acked_open = alert.acknowledged_at is not None and alert.resolved_at is None
        return cls(d, alert.farm_id, f"Frost alert: {alert.subject}", alert.level, acked_open)


def _quiet_until(session, policy: SendPolicy, due: _Due, now: datetime, tz_cache: dict) -> datetime | None:
    if policy.quiet is None or due.level is None or due.level >= policy.quiet.bypass_from:
        return None
    tz = tz_cache.get(due.farm_id)
    if tz is None:
        tz = tz_cache[due.farm_id] = ZoneInfo(session.get(FarmRow, due.farm_id).timezone)
    local = now.astimezone(tz)
    return policy.quiet.ends_after(local) if policy.quiet.contains(local) else None


def send_due(
    session: Session,
    now: datetime,
    transports: Mapping[str, Transport],
    policy: SendPolicy | None = None,
    limit: int = 200,
) -> SendReport:
    """Push pending deliveries through their transports.

    Alert deliveries obey acks and quiet hours; digests and other non-alert
    messages only obey the per-address cap.
    """
    policy = policy or SendPolicy()
    report = SendReport()
    due = session.scalars(
        select(DeliveryRow)
        .where(DeliveryRow.status == "pending", DeliveryRow.next_attempt_at <= now)
        .order_by(DeliveryRow.next_attempt_at, DeliveryRow.id)
        .limit(limit)
    ).all()
    tz_cache: dict[int, ZoneInfo] = {}
    for d in due:
        item = _Due.of(d)
        if item.skip:
            d.status = "skipped"
            continue
        transport = transports.get(d.channel)
        if transport is None:
            report.no_transport += 1
            continue
        until = _quiet_until(session, policy, item, now, tz_cache)
        if until is not None:
            d.next_attempt_at = until
            report.deferred += 1
            continue
        if _recent_to(session, d.address, now - policy.per_address_window) >= policy.per_address_limit:
            d.next_attempt_at = now + policy.per_address_window / 2
            report.deferred += 1
            continue
        _attempt(d, transport, item.subject, now, policy, report)
    session.flush()
    return report


def _attempt(d: DeliveryRow, transport: Transport, subject: str, now: datetime, policy, report: SendReport) -> None:
    d.attempts += 1
    try:
        transport.send(d.address, d.body, subject)
    except DeliveryFailed as exc:
        d.error = str(exc)
        final = not exc.retry or d.attempts >= policy.max_attempts
        if final:
            d.status = "failed"
            report.gave_up += 1
        else:
            d.next_attempt_at = now + policy.retry_after * (2 ** (d.attempts - 1))
            report.failed += 1
        log.warning("delivery failed", extra={"delivery_id": d.id, "channel": d.channel, "attempts": d.attempts,
                                              "final": final, "error": str(exc)})
        return
    d.status = "sent"
    d.sent_at = now
    d.error = None
    report.sent += 1


_ACK = re.compile(r"^\s*(?:ack|ok|got\s*it)\s*#?\s*(\d+)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class InboundResult:
    matched: bool
    alert_id: int | None = None
    reply: str = ""


def _digits(phone: str) -> str:
    return re.sub(r"\D", "", phone)[-10:]


def handle_inbound_sms(session: Session, from_phone: str, text: str, now: datetime) -> InboundResult:
    m = _ACK.match(text)
    if not m:
        return InboundResult(False, reply="Reply ACK followed by the alert number.")
    alert_id = int(m.group(1))
    alert = session.get(AlertRow, alert_id)
    if alert is None:
        return InboundResult(False, alert_id, f"No alert {alert_id}.")
    wanted = _digits(from_phone)
    contact = next(
        (
            c
            for c in session.scalars(select(ContactRow).where(ContactRow.farm_id == alert.farm_id))
            if c.phone and _digits(c.phone) == wanted
        ),
        None,
    )
    if contact is None:
        return InboundResult(False, alert_id, "This number is not on the call list for that farm.")
    if alert.resolved_at is not None:
        return InboundResult(True, alert_id, f"Alert {alert_id} already cleared.")
    acknowledge(session, alert_id, contact.name, now)
    return InboundResult(True, alert_id, f"Thanks {contact.name}, alert {alert_id} acknowledged.")
