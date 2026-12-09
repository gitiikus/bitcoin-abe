from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db import readings as repo
from budline.db.farm_sync import load_blocks
from budline.db.models import (
    AssessmentRow,
    BlockRow,
    EquipmentRow,
    EquipmentRunRow,
    FarmRow,
    StageObservationRow,
    StationRow,
)
from budline.engine import Assessment, Block, EvaluationContext, StageState, evaluate_block
from budline.forecast import forecast_night
from budline.phenology import DEFAULT_TABLES, TableRegistry
from budline.solar import Night, latest_sunrise, night_for
from budline.stations.series import Series

LOOKBACK = timedelta(hours=14)


def current_stage(session: Session, block_pk: int, block: Block, registry: TableRegistry) -> StageState:
    obs = session.scalar(
        select(StageObservationRow)
        .where(StageObservationRow.block_id == block_pk)
        .order_by(StageObservationRow.observed_at.desc())
        .limit(1)
    )
    if obs is not None:
        return StageState(obs.stage, obs.progress, obs.observed_at, obs.source)
    first = block.table(registry).stages[0]
    return StageState(first.code, 0.0, None, "default")


def running_equipment(session: Session, block_pk: int) -> dict[str, datetime]:
    rows = session.execute(
        select(EquipmentRow.code, EquipmentRunRow.started_at)
        .join(EquipmentRunRow, EquipmentRunRow.equipment_id == EquipmentRow.id)
        .where(EquipmentRow.block_id == block_pk, EquipmentRunRow.stopped_at.is_(None))
    ).all()
    return {code: started for code, started in rows}


@dataclass
class FarmSnapshot:
    """Everything evaluate_farm reads from the database, loaded once per run."""

    farm: FarmRow
    blocks: dict[str, Block]
    block_pks: dict[str, int]
    stations: dict[str, Series]
    heights: dict[str, tuple[float, float]]
    night: Night

    @classmethod
    def load(cls, session: Session, farm_id: int, now: datetime) -> FarmSnapshot:
        farm = session.get(FarmRow, farm_id)
        if farm is None:
            raise LookupError(f"farm {farm_id} not found")
        blocks = load_blocks(session, farm_id)
        pks = dict(
            session.execute(
                select(BlockRow.code, BlockRow.id).where(BlockRow.farm_id == farm_id, BlockRow.archived.is_(False))
            ).all()
        )
        codes = {link.station_id for b in blocks.values() for link in b.stations}
        heights_q = select(StationRow.code, StationRow.canopy_height_m, StationRow.upper_height_m).where(
            StationRow.farm_id == farm_id
        )
        return cls(
            farm=farm,
            blocks=blocks,
            block_pks=pks,
            stations=repo.series_for(session, farm_id, codes, now - LOOKBACK, now),
            heights={code: (c, u) for code, c, u in session.execute(heights_q).all()},
            night=night_for(now, farm.lat, farm.lon, ZoneInfo(farm.timezone)),
        )


def _store(session: Session, pk: int, a: Assessment, stage: StageState, now: datetime) -> AssessmentRow:
    row = AssessmentRow(
        block_id=pk,
        evaluated_at=now,
        level=int(a.level),
        canopy_temp_c=a.canopy.temp_c,
        t10_c=a.threshold.t10_c,
        projected_min_c=a.projected_min_c,
        payload=a.to_payload(stage),
    )
    session.add(row)
    return row


def evaluate_farm(
    session: Session,
    farm_id: int,
    now: datetime,
    registry: TableRegistry = DEFAULT_TABLES,
    stale_after: timedelta = timedelta(minutes=20),
) -> list[tuple[Assessment, AssessmentRow]]:
    snap = FarmSnapshot.load(session, farm_id, now)
    in_night = snap.night.contains(now)
    sunrise = latest_sunrise(snap.night, now, snap.farm.lat, snap.farm.lon)
    out = []
    for code, block in sorted(snap.blocks.items()):
        pk = snap.block_pks[code]
        stage = current_stage(session, pk, block, registry)
        ctx = EvaluationContext(
            now=now,
            sunrise=sunrise,
            running=running_equipment(session, pk),
            registry=registry,
            stale_after=stale_after,
            sensor_heights=snap.heights,
        )
        projection = _projection(block, snap.stations, snap.night) if in_night else None
        a = evaluate_block(block, stage, snap.stations, ctx, projection)
        out.append((a, _store(session, pk, a, stage, now)))
    session.flush()
    return out


def _projection(block: Block, stations: Mapping[str, Series], night):
    for link in sorted(block.stations, key=lambda x: -x.weight):
        series = stations.get(link.station_id)
        if series is None or not len(series):
            continue
        fc = forecast_night(night, series)
        if fc.best is not None:
            return fc.best
    return None
