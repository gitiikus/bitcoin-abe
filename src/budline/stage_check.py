from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db.models import BlockRow, BlockStationRow, FarmRow, StageObservationRow, StationRow
from budline.phenology import DEFAULT_TABLES, TableRegistry
from budline.phenology.estimate import spec_for
from budline.rollups import daily_extremes


@dataclass(frozen=True, slots=True)
class StageMiss:
    observed_on: date
    scouted: str
    modelled: str | None
    stages_off: int | None


@dataclass(frozen=True, slots=True)
class ModelCheck:
    block: str
    station: str | None
    misses: tuple[StageMiss, ...]

    @property
    def mean_off(self) -> float | None:
        offs = [m.stages_off for m in self.misses if m.stages_off is not None]
        return sum(offs) / len(offs) if offs else None

    @property
    def verdict(self) -> str:
        m = self.mean_off
        if m is None:
            return "nothing to compare yet"
        if abs(m) < 0.5:
            return "model keeps up with the scouting"
        return f"model runs {abs(m):.1f} stages {'ahead of' if m > 0 else 'behind'} the scouting"


def _primary_station(session: Session, block: BlockRow) -> StationRow | None:
    return session.scalar(
        select(StationRow)
        .join(BlockStationRow, BlockStationRow.station_id == StationRow.id)
        .where(BlockStationRow.block_id == block.id, StationRow.active.is_(True))
        .order_by(BlockStationRow.weight.desc(), StationRow.code)
        .limit(1)
    )


def check_block(session: Session, block: BlockRow, registry: TableRegistry = DEFAULT_TABLES) -> ModelCheck:
    """Run the degree-day model up to each scouting date and see how far off it would have been.

    Positive stages_off means the model thought the buds were further along
    than the scout found. Each comparison runs the model from its biofix on its
    own, ignoring earlier scouting, which is the honest test of the model.
    """
    station = _primary_station(session, block)
    spec = spec_for(block.crop)
    table = registry.lookup(block.crop, block.variety)
    tz = ZoneInfo(session.get(FarmRow, block.farm_id).timezone)
    misses = []
    obs = session.scalars(
        select(StageObservationRow)
        .where(StageObservationRow.block_id == block.id, StageObservationRow.source == "scout")
        .order_by(StageObservationRow.observed_at)
    ).all()
    for o in obs:
        on = o.observed_at.astimezone(tz).date()
        modelled = None
        if station is not None and spec is not None:
            pm = spec.model(on.year)
            days = daily_extremes(session, station.id, pm.model.biofix, on - timedelta(days=1))
            if days:
                modelled = pm.estimate(days).stage
        off = None
        if modelled is not None:
            try:
                off = table.position(modelled) - table.position(o.stage)
            except KeyError:
                off = None
        misses.append(StageMiss(on, o.stage, modelled, off))
    return ModelCheck(block.code, station.code if station else None, tuple(misses))
