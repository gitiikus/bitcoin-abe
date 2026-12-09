from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.alerts.messages import CELSIUS, Formatter, level_word
from budline.db.models import AlertRow, AssessmentRow, BlockRow, ContactRow, DeliveryRow, FarmRow
from budline.engine import RiskLevel
from budline.reports.equipment_use import equipment_use
from budline.reports.frost_events import Extremes
from budline.solar import Night


@dataclass
class BlockNight(Extremes):
    block: str = ""
    equipment_hours: dict[str, float] = field(default_factory=dict)


@dataclass
class Digest:
    farm: str
    night: Night
    blocks: list[BlockNight]
    alerts_opened: int
    alerts_acked: int
    quiet: bool

    @property
    def worst(self) -> RiskLevel:
        return max((b.peak_level for b in self.blocks), default=RiskLevel.CLEAR)


def build_digest(session: Session, farm_id: int, night: Night, now: datetime) -> Digest:
    farm = session.get(FarmRow, farm_id)
    blocks = dict(
        session.execute(
            select(BlockRow.id, BlockRow.code).where(BlockRow.farm_id == farm_id, BlockRow.archived.is_(False))
        ).all()
    )
    nights = {code: BlockNight(block=code) for code in blocks.values()}
    rows = session.scalars(
        select(AssessmentRow).where(
            AssessmentRow.block_id.in_(blocks),
            AssessmentRow.evaluated_at >= night.sunset,
            AssessmentRow.evaluated_at <= night.sunrise,
        )
    )
    for r in rows:
        minutes = int((r.payload or {}).get("minutes_below_t10", 0))
        nights[blocks[r.block_id]].add(r.level, r.canopy_temp_c, r.t10_c, minutes)
    for u in equipment_use(session, farm_id, night.sunset, night.sunrise, now):
        if u.block in nights and u.hours > 0:
            nights[u.block].equipment_hours[u.equipment] = round(u.hours, 1)
    alerts = session.scalars(
        select(AlertRow).where(
            AlertRow.farm_id == farm_id, AlertRow.opened_at >= night.sunset, AlertRow.opened_at <= night.sunrise
        )
    ).all()
    ordered = sorted(nights.values(), key=lambda b: (-int(b.peak_level), b.block))
    quiet = all(b.peak_level < RiskLevel.WATCH and not b.equipment_hours for b in ordered) and not alerts
    return Digest(
        farm.name,
        night,
        ordered,
        len(alerts),
        sum(1 for a in alerts if a.acknowledged_at is not None),
        quiet,
    )


_WORDS = {
    "en": {
        "subject": "{farm}: frost night of {day} ({worst})",
        "quiet": "Quiet night, nothing came close.",
        "low": "low {t}",
        "margin": "{d} to T10",
        "below": "{m} min under T10",
        "ran": "ran {items}",
        "alerts": "{n} alerts, {a} acknowledged",
        "no_data": "no readings",
    },
    "es": {
        "subject": "{farm}: noche de helada del {day} ({worst})",
        "quiet": "Noche tranquila, sin riesgo.",
        "low": "mínima {t}",
        "margin": "{d} sobre T10",
        "below": "{m} min bajo T10",
        "ran": "funcionó {items}",
        "alerts": "{n} alertas, {a} confirmadas",
        "no_data": "sin datos",
    },
}


def render_digest(d: Digest, fmt: Formatter = CELSIUS, lang: str = "en") -> tuple[str, str]:
    w = _WORDS.get(lang, _WORDS["en"])
    subject = w["subject"].format(farm=d.farm, day=d.night.evening.isoformat(), worst=level_word(d.worst, lang))
    if d.quiet:
        return subject, w["quiet"]
    lines = []
    for b in d.blocks:
        parts = [f"{b.block}: {level_word(b.peak_level, lang)}"]
        if b.min_canopy_c is None:
            parts.append(w["no_data"])
        else:
            parts.append(w["low"].format(t=fmt.temp(b.min_canopy_c)))
            parts.append(w["margin"].format(d=fmt.delta(b.min_margin_c)))
        if b.longest_below_t10_min:
            parts.append(w["below"].format(m=b.longest_below_t10_min))
        if b.equipment_hours:
            parts.append(w["ran"].format(items=", ".join(f"{k} {v}h" for k, v in sorted(b.equipment_hours.items()))))
        lines.append(", ".join(parts))
    lines.append(w["alerts"].format(n=d.alerts_opened, a=d.alerts_acked))
    return subject, "\n".join(lines)


def queue_digest(session: Session, farm_id: int, night: Night, now: datetime) -> list[DeliveryRow]:
    """One digest per opted-in contact, by email or webhook. Texting a whole night summary helps nobody."""
    digest = build_digest(session, farm_id, night, now)
    contacts = session.scalars(
        select(ContactRow).where(
            ContactRow.farm_id == farm_id, ContactRow.active.is_(True), ContactRow.wants_digest.is_(True)
        )
    ).all()
    out = []
    for c in contacts:
        subject, body = render_digest(digest, Formatter(c.units or "C"), c.language or "en")
        for channel, address in (("email", c.email), ("webhook", c.webhook_url)):
            if not address:
                continue
            d = DeliveryRow(
                farm_id=farm_id,
                kind="digest",
                subject=subject,
                contact_id=c.id,
                channel=channel,
                address=address,
                body=body,
                next_attempt_at=now,
                created_at=now,
            )
            session.add(d)
            out.append(d)
    session.flush()
    return out
