from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from budline.alerts.channels import DeliveryFailed, Transport
from budline.alerts.lifecycle import acknowledge
from budline.db.models import AlertRow, ContactRow, DeliveryRow, FarmRow
from budline.engine import RiskLevel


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
    errors: list[str] = field(default_factory=list)


def _recent_to(session: Session, address: str, since: datetime) -> int:
    return session.scalar(
        select(func.count()).select_from(DeliveryRow).where(
            DeliveryRow.address == address, DeliveryRow.status == "sent", DeliveryRow.sent_at >= since
        )
    )


def send_due(
    session: Session,
    now: datetime,
    transports: Mapping[str, Transport],
    policy: SendPolicy | None = None,
    limit: int = 200,
) -> SendReport:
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
        alert: AlertRow = d.alert
        if alert.acknowledged_at is not None and not d.body.startswith("CLEAR"):
            d.status = "skipped"
            continue
        transport = transports.get(d.channel)
        if transport is None:
            report.no_transport += 1
            continue
        if policy.quiet is not None and alert.level < policy.quiet.bypass_from:
            tz = tz_cache.get(alert.farm_id)
            if tz is None:
                tz = tz_cache[alert.farm_id] = ZoneInfo(session.get(FarmRow, alert.farm_id).timezone)
            local = now.astimezone(tz)
            if policy.quiet.contains(local):
                d.next_attempt_at = policy.quiet.ends_after(local)
                report.deferred += 1
                continue
        if _recent_to(session, d.address, now - policy.per_address_window) >= policy.per_address_limit:
            d.next_attempt_at = now + policy.per_address_window / 2
            report.deferred += 1
            continue
        d.attempts += 1
        try:
            transport.send(d.address, d.body, f"Frost alert: {alert.subject}")
        except DeliveryFailed as exc:
            d.error = str(exc)
            report.errors.append(f"{d.channel} {d.address}: {exc}")
            if not exc.retry or d.attempts >= policy.max_attempts:
                d.status = "failed"
                report.gave_up += 1
            else:
                d.next_attempt_at = now + policy.retry_after * (2 ** (d.attempts - 1))
                report.failed += 1
            continue
        d.status = "sent"
        d.sent_at = now
        d.error = None
        report.sent += 1
    session.flush()
    return report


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
