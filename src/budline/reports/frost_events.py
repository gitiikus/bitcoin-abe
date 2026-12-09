from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db.models import AssessmentRow, BlockRow
from budline.engine import RiskLevel


@dataclass
class FrostEvent:
    block: str
    started_at: datetime
    ended_at: datetime
    peak_level: RiskLevel
    min_canopy_c: float | None
    min_margin_c: float | None
    longest_below_t10_min: int
    equipment_started: set[str] = field(default_factory=set)
    samples: int = 0

    @property
    def duration(self) -> timedelta:
        return self.ended_at - self.started_at

    @property
    def damage_suspected(self) -> bool:
        return self.peak_level >= RiskLevel.DAMAGE_LIKELY


@dataclass(frozen=True, slots=True)
class Point:
    at: datetime
    level: int
    canopy_c: float | None
    t10_c: float
    minutes_below: int
    starts: tuple[str, ...]


def points_from_rows(rows: Iterable[AssessmentRow]) -> list[Point]:
    out = []
    for r in rows:
        decisions = (r.payload or {}).get("decisions", {})
        starts = tuple(sorted(k for k, d in decisions.items() if d.get("verdict") == "start"))
        out.append(
            Point(r.evaluated_at, r.level, r.canopy_temp_c, r.t10_c, int(r.payload.get("minutes_below_t10", 0)), starts)
        )
    return out


def detect_events(
    block: str,
    points: Sequence[Point],
    open_at: RiskLevel = RiskLevel.WARNING,
    max_gap: timedelta = timedelta(minutes=45),
) -> list[FrostEvent]:
    """Group consecutive assessments at or above open_at into events.

    A gap longer than max_gap between qualifying points splits an event; a
    stretch where the worker was down should not glue two nights together.
    """
    events: list[FrostEvent] = []
    current: FrostEvent | None = None
    last_at: datetime | None = None
    for p in sorted(points, key=lambda x: x.at):
        hot = p.level >= open_at
        if not hot or (current is not None and last_at is not None and p.at - last_at > max_gap):
            if current is not None:
                events.append(current)
                current = None
        if not hot:
            last_at = p.at
            continue
        margin = p.canopy_c - p.t10_c if p.canopy_c is not None else None
        if current is None:
            current = FrostEvent(block, p.at, p.at, RiskLevel(p.level), p.canopy_c, margin, p.minutes_below)
        current.ended_at = p.at
        current.peak_level = max(current.peak_level, RiskLevel(p.level))
        if p.canopy_c is not None and (current.min_canopy_c is None or p.canopy_c < current.min_canopy_c):
            current.min_canopy_c = p.canopy_c
        if margin is not None and (current.min_margin_c is None or margin < current.min_margin_c):
            current.min_margin_c = margin
        current.longest_below_t10_min = max(current.longest_below_t10_min, p.minutes_below)
        current.equipment_started.update(p.starts)
        current.samples += 1
        last_at = p.at
    if current is not None:
        events.append(current)
    return events


def farm_events(session: Session, farm_id: int, start: datetime, end: datetime) -> list[FrostEvent]:
    blocks = dict(session.execute(select(BlockRow.id, BlockRow.code).where(BlockRow.farm_id == farm_id)).all())
    if not blocks:
        return []
    rows = session.scalars(
        select(AssessmentRow)
        .where(
            AssessmentRow.block_id.in_(blocks),
            AssessmentRow.evaluated_at >= start,
            AssessmentRow.evaluated_at < end,
        )
        .order_by(AssessmentRow.block_id, AssessmentRow.evaluated_at)
    ).all()
    by_block: dict[int, list[AssessmentRow]] = {}
    for r in rows:
        by_block.setdefault(r.block_id, []).append(r)
    out: list[FrostEvent] = []
    for pk, rs in by_block.items():
        out.extend(detect_events(blocks[pk], points_from_rows(rs)))
    return sorted(out, key=lambda e: (e.started_at, e.block))
