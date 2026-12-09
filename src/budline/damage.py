from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline import audit
from budline.db.models import AssessmentRow, BlockRow, DamageSampleRow
from budline.phenology import DEFAULT_TABLES, StageThreshold, TableRegistry
from budline.solar import frost_night


@dataclass(frozen=True, slots=True)
class Comparison:
    night_of: date
    stage: str
    min_canopy_c: float | None
    expected_kill: float | None
    observed_kill: float
    buds_cut: int

    @property
    def surprise(self) -> float | None:
        """Positive when more buds died than the tables predicted."""
        if self.expected_kill is None:
            return None
        return self.observed_kill - self.expected_kill


@dataclass(frozen=True, slots=True)
class HardinessShift:
    block: str
    nights: int
    buds: int
    shift_c: float

    @property
    def describe(self) -> str:
        if abs(self.shift_c) < 0.2:
            return f"{self.block} behaves like the published tables"
        way = "tender" if self.shift_c > 0 else "hardy"
        return f"{self.block} looks {abs(self.shift_c):.1f}C more {way} than the tables over {self.nights} nights"


def record_sample(
    session: Session,
    block: BlockRow,
    night_of: date,
    stage: str,
    buds_cut: int,
    buds_dead: int,
    at: datetime,
    observer: str,
    note: str | None = None,
    registry: TableRegistry = DEFAULT_TABLES,
) -> DamageSampleRow:
    if buds_cut <= 0 or not 0 <= buds_dead <= buds_cut:
        raise ValueError("dead buds must be between zero and the number cut")
    registry.require_stage(block.crop, block.variety, stage)
    if at.date() < night_of:
        raise ValueError("a sample cannot be taken before the night it describes")
    row = DamageSampleRow(block_id=block.id, night_of=night_of, sampled_at=at, stage=stage, buds_cut=buds_cut,
                          buds_dead=buds_dead, observer=observer, note=note)
    session.add(row)
    session.flush()
    audit.record(session, at, observer, "damage.sample", f"block:{block.code}", block.farm_id,
                 night_of=night_of.isoformat(), cut=buds_cut, dead=buds_dead)
    return row


def night_minimum(session: Session, block: BlockRow, night_of: date) -> float | None:
    night = frost_night(night_of, block.lat, block.lon)
    rows = session.scalars(
        select(AssessmentRow.canopy_temp_c).where(
            AssessmentRow.block_id == block.id,
            AssessmentRow.evaluated_at >= night.sunset,
            AssessmentRow.evaluated_at <= night.sunrise,
            AssessmentRow.canopy_temp_c.is_not(None),
        )
    ).all()
    return min(rows, default=None)


def compare(session: Session, block: BlockRow, registry: TableRegistry = DEFAULT_TABLES) -> list[Comparison]:
    table = registry.lookup(block.crop, block.variety)
    samples = session.scalars(
        select(DamageSampleRow).where(DamageSampleRow.block_id == block.id).order_by(DamageSampleRow.night_of)
    ).all()
    grouped: dict[tuple[date, str], list[DamageSampleRow]] = {}
    for s in samples:
        grouped.setdefault((s.night_of, s.stage), []).append(s)
    out = []
    for (night_of, stage), rows in grouped.items():
        cut = sum(r.buds_cut for r in rows)
        dead = sum(r.buds_dead for r in rows)
        low = night_minimum(session, block, night_of)
        expected = table.stage(stage).kill_fraction(low) if low is not None else None
        out.append(Comparison(night_of, stage, low, expected, dead / cut, cut))
    return out


def _shift_for(threshold: StageThreshold, low: float, observed: float) -> float:
    """How far the curve would have to move for this night's observed kill to sit on it."""
    clipped = min(max(observed, 0.02), 0.98)
    return low - threshold.temp_for_kill(clipped)


def hardiness_shift(
    block_code: str, comps: Sequence[Comparison], table, min_buds: int = 50
) -> HardinessShift | None:
    """Bud-weighted mean shift of T10/T90 that best fits the cuttings.

    Positive means the buds died warmer than the tables say (tender), so
    thresholds should move up. Nights with almost no damage or almost total
    loss say little about where the curve sits and are clipped, not trusted.
    """
    usable = [c for c in comps if c.min_canopy_c is not None and c.buds_cut >= min_buds]
    if not usable:
        return None
    total = sum(c.buds_cut for c in usable)
    shift = math.fsum(_shift_for(table.stage(c.stage), c.min_canopy_c, c.observed_kill) * c.buds_cut
                      for c in usable) / total
    return HardinessShift(block_code, len({c.night_of for c in usable}), total, round(shift, 2))


def farm_comparisons(session: Session, farm_id: int, registry: TableRegistry = DEFAULT_TABLES):
    blocks = session.scalars(
        select(BlockRow).where(BlockRow.farm_id == farm_id, BlockRow.archived.is_(False)).order_by(BlockRow.code)
    )
    return [(b.code, c) for b in blocks for c in compare(session, b, registry)]
