from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.config.settings import Settings
from budline.db import readings as repo
from budline.db.farm_sync import load_blocks
from budline.db.models import (
    AssessmentRow,
    BlockRow,
    EquipmentRow,
    EquipmentRunRow,
    FarmRow,
    ForecastSnapshotRow,
    StationDayRow,
    StationRow,
)
from budline.engine import Assessment, Block, EvaluationContext, StageState, evaluate_block
from budline.forecast import HourlyPoint, Projection, SiteFormula, forecast_night, night_projection
from budline.forecast.history import formula_from_json
from budline.operations import latest_observation
from budline.phenology import DEFAULT_TABLES, TableRegistry
from budline.phenology.estimate import anchored_estimate, chill_biofix, spec_for
from budline.rollups import daily_extremes
from budline.solar import Night, latest_sunrise, night_for
from budline.stations.series import Series

LOOKBACK = timedelta(hours=14)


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


@dataclass
class FarmSnapshot:
    """Everything evaluate_farm reads from the database, loaded once per run."""

    farm: FarmRow
    blocks: dict[str, Block]
    block_pks: dict[str, int]
    stations: dict[str, Series]
    heights: dict[str, tuple[float, float]]
    elevations: dict[str, float]
    formulas: dict[str, SiteFormula]
    night: Night
    station_pks: dict[str, int]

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
        cols = (StationRow.code, StationRow.id, StationRow.canopy_height_m, StationRow.upper_height_m,
                StationRow.elevation_m, StationRow.site_formula)
        station_q = select(*cols).where(StationRow.farm_id == farm_id, StationRow.active.is_(True))
        station_rows = session.execute(station_q).all()
        return cls(
            farm=farm,
            blocks=blocks,
            block_pks=pks,
            stations=repo.series_for(session, farm_id, [r[0] for r in station_rows], now - LOOKBACK, now),
            heights={r[0]: (r[2], r[3]) for r in station_rows},
            elevations={r[0]: r[4] for r in station_rows},
            formulas={r[0]: f for r in station_rows if (f := formula_from_json(r[5])) is not None},
            night=night_for(now, farm.lat, farm.lon, ZoneInfo(farm.timezone)),
            station_pks={code: pk for code, pk, *_ in station_rows},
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
    settings: Settings | None = None,
) -> list[tuple[Assessment, AssessmentRow]]:
    settings = settings or Settings()
    snap = FarmSnapshot.load(session, farm_id, now)
    in_night = snap.night.contains(now)
    sunrise = latest_sunrise(snap.night, now, snap.farm.lat, snap.farm.lon)
    external = external_projection(session, farm_id, snap.night, now) if in_night else None
    out = []
    for code, block in sorted(snap.blocks.items()):
        pk = snap.block_pks[code]
        primary = _primary_station_pk(snap, block)
        stage = current_stage(session, pk, block, registry, now, ZoneInfo(snap.farm.timezone), primary)
        ctx = EvaluationContext.from_settings(
            settings, now, sunrise=sunrise, running=running_equipment(session, pk), registry=registry,
            sensor_heights=snap.heights, elevations=snap.elevations,
        )
        projection = _projection(block, snap, external) if in_night else None
        a = evaluate_block(block, stage, snap.stations, ctx, projection)
        out.append((a, _store(session, pk, a, stage, now)))
    session.flush()
    return out


def _primary_station_pk(snap: FarmSnapshot, block: Block) -> int | None:
    for link in sorted(block.stations, key=lambda x: -x.weight):
        pk = snap.station_pks.get(link.station_id)
        if pk is not None:
            return pk
    return None


SNAPSHOT_MAX_AGE = timedelta(hours=12)


def external_projection(session: Session, farm_id: int, night: Night, now: datetime) -> Projection | None:
    snap = session.scalar(
        select(ForecastSnapshotRow)
        .where(ForecastSnapshotRow.farm_id == farm_id, ForecastSnapshotRow.fetched_at >= now - SNAPSHOT_MAX_AGE)
        .order_by(ForecastSnapshotRow.fetched_at.desc())
        .limit(1)
    )
    if snap is None:
        return None
    points = [HourlyPoint(**{**p, "at": datetime.fromisoformat(p["at"])}) for p in snap.points]
    return night_projection(points, night)


def _projection(block: Block, snap: FarmSnapshot, extra: Projection | None):
    """Blend the best station's projections, with its site formula if one is calibrated, and the gridded forecast."""
    extras = [extra] if extra is not None else []
    for link in sorted(block.stations, key=lambda x: -x.weight):
        series = snap.stations.get(link.station_id)
        if not series:
            continue
        fc = forecast_night(snap.night, series, snap.formulas.get(link.station_id), extra=extras)
        if fc.best is not None:
            return fc.best
    return extra
