from __future__ import annotations

from collections.abc import Mapping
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
from budline.solar import night_for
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


def assessment_payload(a: Assessment, stage: StageState) -> dict:
    return {
        "stage": stage.stage,
        "stage_progress": stage.progress,
        "stage_source": stage.source,
        "t90_c": a.threshold.t90_c,
        "kill_fraction": a.kill_fraction_now,
        "reasons": list(a.risk.reasons),
        "minutes_below_t10": a.risk.minutes_below_t10,
        "stations_used": list(a.canopy.stations_used),
        "stale": list(a.canopy.stale),
        "inversion_c": a.canopy.inversion_c,
        "wind_mps": a.canopy.wind_mps,
        "dew_point_c": a.canopy.dew_point_c,
        "decisions": {
            k: {"verdict": d.verdict.value, "reasons": list(d.reasons), "warnings": list(d.warnings)}
            for k, d in a.decisions.items()
        },
        "notes": list(a.notes),
    }


def evaluate_farm(
    session: Session,
    farm_id: int,
    now: datetime,
    registry: TableRegistry = DEFAULT_TABLES,
    stale_after: timedelta = timedelta(minutes=20),
) -> list[tuple[Assessment, AssessmentRow]]:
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
    stations = repo.series_for(session, farm_id, codes, now - LOOKBACK, now)
    night = night_for(now, farm.lat, farm.lon, ZoneInfo(farm.timezone))
    heights = {
        code: (canopy, upper)
        for code, canopy, upper in session.execute(
            select(StationRow.code, StationRow.canopy_height_m, StationRow.upper_height_m).where(
                StationRow.farm_id == farm_id
            )
        ).all()
    }

    out = []
    for code, block in sorted(blocks.items()):
        pk = pks[code]
        stage = current_stage(session, pk, block, registry)
        projection = _projection(block, stations, night)
        ctx = EvaluationContext(
            now=now,
            sunrise=night.sunrise if night.contains(now) or now < night.sunrise else None,
            running=running_equipment(session, pk),
            registry=registry,
            stale_after=stale_after,
            sensor_heights=heights,
        )
        a = evaluate_block(block, stage, stations, ctx, projection)
        row = AssessmentRow(
            block_id=pk,
            evaluated_at=now,
            level=int(a.level),
            canopy_temp_c=a.canopy.temp_c,
            t10_c=a.threshold.t10_c,
            projected_min_c=a.projected_min_c,
            payload=assessment_payload(a, stage),
        )
        session.add(row)
        out.append((a, row))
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
