from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.config.settings import Settings
from budline.db.models import (
    AssessmentRow,
    EquipmentRow,
    EquipmentRunRow,
    StationDayRow,
)
from budline.engine import Assessment, Block, EquipmentRules, EvaluationContext, StageState, evaluate_block
from budline.forecast import Projection
from budline.operations import latest_observation
from budline.phenology import DEFAULT_TABLES, TableRegistry
from budline.phenology.estimate import anchored_estimate, chill_biofix, spec_for
from budline.rollups import daily_extremes
from budline.snapshot import FarmSnapshot, block_projection, external_projection, primary_station_pk
from budline.solar import latest_sunrise

MIN_MODEL_COVERAGE = 0.8


def current_stage(
    session: Session,
    block_pk: int,
    block: Block,
    registry: TableRegistry,
    now: datetime | None = None,
    tz: ZoneInfo | None = None,
    station_pk: int | None = None,
) -> StageState:
    """Best guess at the block's stage today.

    A scouted stage is the anchor and the degree days since then move it
    forward. With no scouting, the crop model runs from its biofix. Either
    way the model is only trusted when the rolled-up station days cover most
    of the span; otherwise the last scouted stage (or the first stage) stands.
    """
    obs = latest_observation(session, block_pk)
    table = block.table(registry)
    fallback = (
        StageState(obs.stage, obs.progress, obs.observed_at, obs.source)
        if obs is not None
        else StageState(table.stages[0].code, 0.0, None, "default")
    )
    if now is None or tz is None or station_pk is None:
        return fallback
    today = now.astimezone(tz).date()
    spec = spec_for(block.crop)
    if spec is None:
        return fallback
    chill = session.execute(
        select(StationDayRow.day, StationDayRow.chill_hours).where(
            StationDayRow.station_id == station_pk, StationDayRow.day >= date(today.year - 1, 9, 1),
            StationDayRow.day < today,
        )
    ).all()
    pm = spec.model(today.year, chill_biofix(chill, spec.chill_hours_needed))
    if obs is not None:
        first = obs.observed_at.astimezone(tz).date() + timedelta(days=1)
    else:
        first = pm.model.biofix or date(today.year, 1, 1)
    last = today - timedelta(days=1)
    if last < first:
        return fallback
    days = daily_extremes(session, station_pk, first, last)
    span = (last - first).days + 1
    if len(days) < MIN_MODEL_COVERAGE * span:
        return fallback
    if obs is not None:
        est = anchored_estimate(pm, obs.stage, obs.progress, days)
        source = "scout+model"
    else:
        est = pm.estimate(days)
        source = "model"
    if est is None:
        return fallback
    try:
        table.stage(est.stage)
    except KeyError:
        return fallback
    return StageState(est.stage, round(est.progress, 3), obs.observed_at if obs else None, source)


def running_equipment(session: Session, block_pk: int) -> dict[str, datetime]:
    rows = session.execute(
        select(EquipmentRow.code, EquipmentRunRow.started_at)
        .join(EquipmentRunRow, EquipmentRunRow.equipment_id == EquipmentRow.id)
        .where(EquipmentRow.block_id == block_pk, EquipmentRunRow.stopped_at.is_(None))
    ).all()
    return {code: started for code, started in rows}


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


def assess_snapshot(
    session: Session,
    snap: FarmSnapshot,
    now: datetime,
    running: Mapping[str, Mapping[str, datetime]],
    registry: TableRegistry = DEFAULT_TABLES,
    settings: Settings | None = None,
    stages: Mapping[str, StageState] | None = None,
    external: Projection | None = None,
    rules: EquipmentRules | None = None,
    project: bool | None = None,
) -> list[tuple[str, Assessment, StageState]]:
    """Run the engine over every block in a snapshot without storing anything.

    running maps block code to that block's running equipment. stages, when
    given, skips the per-block stage lookup (replays reuse one per night).
    project forces the overnight projection on or off; by default it runs
    only while the snapshot's night is under way.
    """
    settings = settings or Settings()
    tz = ZoneInfo(snap.farm.timezone)
    in_night = snap.night.contains(now) if project is None else project
    sunrise = latest_sunrise(snap.night, now, snap.farm.lat, snap.farm.lon)
    out = []
    for code, block in sorted(snap.blocks.items()):
        stage = (stages or {}).get(code) or current_stage(
            session, snap.block_pks[code], block, registry, now, tz, primary_station_pk(snap, block)
        )
        ctx = EvaluationContext.from_settings(
            settings, now, sunrise=sunrise, running=running.get(code, {}), registry=registry,
            sensor_heights=snap.heights, elevations=snap.elevations, rules=rules or EquipmentRules(),
        )
        projection = block_projection(block, snap, external) if in_night else None
        out.append((code, evaluate_block(block, stage, snap.stations, ctx, projection), stage))
    return out


def evaluate_farm(
    session: Session,
    farm_id: int,
    now: datetime,
    registry: TableRegistry = DEFAULT_TABLES,
    settings: Settings | None = None,
) -> list[tuple[Assessment, AssessmentRow]]:
    snap = FarmSnapshot.load(session, farm_id, now)
    external = external_projection(session, farm_id, snap.night, now) if snap.night.contains(now) else None
    running = {code: running_equipment(session, pk) for code, pk in snap.block_pks.items()}
    results = assess_snapshot(session, snap, now, running, registry, settings, external=external)
    out = [(a, _store(session, snap.block_pks[code], a, stage, now)) for code, a, stage in results]
    session.flush()
    return out
