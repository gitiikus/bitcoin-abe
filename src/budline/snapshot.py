from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db import readings as repo
from budline.db.farm_sync import load_blocks
from budline.db.models import (
    BlockRow,
    FarmRow,
    ForecastSnapshotRow,
    StationRow,
)
from budline.engine import Block
from budline.forecast import HourlyPoint, Projection, SiteFormula, forecast_night, night_projection
from budline.forecast.history import formula_from_json
from budline.solar import Night, night_for
from budline.stations.series import Series

LOOKBACK = timedelta(hours=14)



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


def primary_station_pk(snap: FarmSnapshot, block: Block) -> int | None:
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


def block_projection(block: Block, snap: FarmSnapshot, extra: Projection | None):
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
