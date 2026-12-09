from __future__ import annotations

from dataclasses import asdict

from sqlalchemy import delete, select

from budline.db.models import ForecastSnapshotRow
from budline.forecast.external import ForecastError, fetch_json, parse_nws_gridpoint
from budline.jobs.handlers.common import farm_of
from budline.jobs.worker import JobContext

KEEP_SNAPSHOTS = 12


def run_fetch_forecast(ctx: JobContext) -> dict:
    farm = farm_of(ctx)
    if not farm.forecast_url:
        return {"skipped": "no forecast_url on farm"}
    try:
        points = parse_nws_gridpoint(fetch_json(farm.forecast_url))
    except ForecastError as exc:
        raise RuntimeError(str(exc)) from None
    ctx.session.add(
        ForecastSnapshotRow(
            farm_id=farm.id,
            provider="nws",
            fetched_at=ctx.now,
            source=farm.forecast_url,
            points=[{**asdict(p), "at": p.at.isoformat()} for p in points],
        )
    )
    ctx.session.flush()
    keep = select(ForecastSnapshotRow.id).where(ForecastSnapshotRow.farm_id == farm.id).order_by(
        ForecastSnapshotRow.fetched_at.desc()
    ).limit(KEEP_SNAPSHOTS)
    ctx.session.execute(
        delete(ForecastSnapshotRow)
        .where(ForecastSnapshotRow.farm_id == farm.id, ForecastSnapshotRow.id.not_in(keep))
        .execution_options(synchronize_session=False)
    )
    return {"hours": len(points)}
