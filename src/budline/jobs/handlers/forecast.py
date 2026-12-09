from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from budline.db.models import ForecastSnapshotRow, StationRow
from budline.forecast.history import recalibrate
from budline.forecast.providers import ForecastError, HourlyPoint, fetch
from budline.jobs.handlers.common import farm_of
from budline.jobs.worker import JobContext

KEEP_SNAPSHOTS = 12


def store_snapshot(
    session: Session, farm_id: int, provider: str, source: str, points: list[HourlyPoint], at: datetime
) -> ForecastSnapshotRow:
    """Add a snapshot and drop all but the newest few for the farm."""
    row = ForecastSnapshotRow(
        farm_id=farm_id, provider=provider, fetched_at=at, source=source, points=[p.to_json() for p in points]
    )
    session.add(row)
    session.flush()
    newest = (
        select(ForecastSnapshotRow.id)
        .where(ForecastSnapshotRow.farm_id == farm_id)
        .order_by(ForecastSnapshotRow.fetched_at.desc())
        .limit(KEEP_SNAPSHOTS)
    )
    session.execute(
        delete(ForecastSnapshotRow)
        .where(ForecastSnapshotRow.farm_id == farm_id, ForecastSnapshotRow.id.not_in(newest))
        .execution_options(synchronize_session=False)
    )
    return row


def run_fetch_forecast(ctx: JobContext) -> dict:
    farm = farm_of(ctx)
    if not farm.forecast_url:
        return {"skipped": "no forecast_url on farm"}
    try:
        provider, points = fetch(farm.forecast_url)
    except ForecastError as exc:
        raise RuntimeError(str(exc)) from None
    store_snapshot(ctx.session, farm.id, provider.name, farm.forecast_url, points, ctx.now)
    return {"provider": provider.name, "hours": len(points)}


def run_calibrate_sites(ctx: JobContext) -> dict:
    """Refit each station's sunset-to-dawn formula from the last six weeks of its own nights."""
    farm = farm_of(ctx)
    last = ctx.now.astimezone(ZoneInfo(farm.timezone)).date() - timedelta(days=1)
    out = {}
    for st in ctx.session.scalars(select(StationRow).where(StationRow.farm_id == farm.id, StationRow.active)):
        f = recalibrate(ctx.session, st, farm.lat, farm.lon, last)
        out[st.code] = None if f is None else {"nights": f.nights, "sd": round(f.residual_sd, 2)}
        ctx.heartbeat()
    return out
