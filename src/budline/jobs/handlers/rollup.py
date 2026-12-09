from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from budline.db.models import StationRow
from budline.jobs.handlers.common import farm_of
from budline.jobs.worker import JobContext
from budline.rollups import rollup_station


def run_rollup_days(ctx: JobContext) -> dict:
    """Recompute the last few local days for every active station on a farm.

    Late logger downloads land after the fact, so each run redoes a short
    window instead of only yesterday.
    """
    farm = farm_of(ctx)
    tz = ZoneInfo(farm.timezone)
    days_back = int(ctx.payload.get("days", 3))
    last = ctx.now.astimezone(tz).date() - timedelta(days=1)
    first = last - timedelta(days=days_back - 1)
    stations = ctx.session.scalars(
        select(StationRow).where(StationRow.farm_id == farm.id, StationRow.active.is_(True))
    ).all()
    out = {}
    for st in stations:
        rows = rollup_station(ctx.session, st, tz, first, last)
        out[st.code] = sum(1 for r in rows if r.samples)
        ctx.heartbeat()
    return {"first": first.isoformat(), "last": last.isoformat(), "days_with_data": out}
