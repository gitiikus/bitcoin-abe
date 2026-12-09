from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db.models import AssessmentRow, BlockRow
from budline.engine import RiskLevel


@dataclass
class Extremes:
    """Running worst-case figures over a run of assessments. Shared by events and digests."""

    peak_level: RiskLevel = RiskLevel.CLEAR
    min_canopy_c: float | None = None
    min_margin_c: float | None = None
    longest_below_t10_min: int = 0
    samples: int = 0

    def add(self, level: int, canopy_c: float | None, t10_c: float, minutes_below: int) -> None:
        self.peak_level = max(self.peak_level, RiskLevel(level))
        if canopy_c is not None:
            if self.min_canopy_c is None or canopy_c < self.min_canopy_c:
                self.min_canopy_c = canopy_c
            margin = canopy_c - t10_c
            if self.min_margin_c is None or margin < self.min_margin_c:
                self.min_margin_c = margin
        self.longest_below_t10_min = max(self.longest_below_t10_min, minutes_below)
        self.samples += 1


@dataclass
class FrostEvent(Extremes):
    block: str = ""
    started_at: datetime | None = None
    ended_at: datetime | None = None
    equipment_started: set[str] = field(default_factory=set)

    @property
    def duration(self) -> timedelta:
        return self.ended_at - self.started_at

    @property
    def damage_suspected(self) -> bool:
        return self.peak_level >= RiskLevel.DAMAGE_LIKELY

    def as_dict(self) -> dict:
        return {
            "block": self.block,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "peak": self.peak_level.label,
            "min_canopy_c": self.min_canopy_c,
            "min_margin_c": self.min_margin_c,
            "longest_below_t10_min": self.longest_below_t10_min,
            "equipment_started": sorted(self.equipment_started),
            "damage_suspected": self.damage_suspected,
        }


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
        gap = last_at is not None and p.at - last_at > max_gap
        if current is not None and (not hot or gap):
            events.append(current)
            current = None
        last_at = p.at
        if not hot:
            continue
        if current is None:
            current = FrostEvent(block=block, started_at=p.at)
        current.ended_at = p.at
        current.add(p.level, p.canopy_c, p.t10_c, p.minutes_below)
        current.equipment_started.update(p.starts)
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
