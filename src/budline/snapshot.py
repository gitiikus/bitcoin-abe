from __future__ import annotations

from dataclasses import dataclass, replace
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
    def load(cls, session: Session, farm_id: int, now: datetime, since: datetime | None = None) -> FarmSnapshot:
        """Load blocks and station readings up to now, from since (default LOOKBACK before now)."""
        farm = session.get(FarmRow, farm_id)
        if farm is None:
            raise LookupError(f"farm {farm_id} not found")
        stations = _active_stations(session, farm_id)
        return cls(
            farm=farm,
            blocks=load_blocks(session, farm_id),
            block_pks=_block_pks(session, farm_id),
            stations=repo.series_for(session, farm_id, list(stations), since or now - LOOKBACK, now),
            heights={code: (st.canopy_height_m, st.upper_height_m) for code, st in stations.items()},
            elevations={code: st.elevation_m for code, st in stations.items()},
            formulas={code: f for code, st in stations.items() if (f := formula_from_json(st.site_formula))},
            night=night_for(now, farm.lat, farm.lon, ZoneInfo(farm.timezone)),
            station_pks={code: st.id for code, st in stations.items()},
        )

    def as_of(self, moment: datetime) -> FarmSnapshot:
        """The same farm seen at an earlier moment: only readings up to then, within the usual lookback."""
        visible = {code: s.window(moment - LOOKBACK, moment) for code, s in self.stations.items()}
        return replace(self, stations=visible)


def _active_stations(session: Session, farm_id: int) -> dict[str, StationRow]:
    rows = session.scalars(select(StationRow).where(StationRow.farm_id == farm_id, StationRow.active.is_(True)))
    return {st.code: st for st in rows}


def _block_pks(session: Session, farm_id: int) -> dict[str, int]:
    return dict(
        session.execute(
            select(BlockRow.code, BlockRow.id).where(BlockRow.farm_id == farm_id, BlockRow.archived.is_(False))
        ).all()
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
    points = [HourlyPoint.from_json(p) for p in snap.points]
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
