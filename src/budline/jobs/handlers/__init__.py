from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from budline.alerts.channels import Transport
from budline.alerts.sender import SendPolicy
from budline.db.models import FarmRow
from budline.jobs.handlers.alerting import (
    make_sender,
    run_equipment_check,
    run_escalations,
    run_evaluate_farm,
    run_station_check,
    run_supply_check,
)
from budline.jobs.handlers.common import (
    BACKFILL,
    CALIBRATE_SITES,
    EQUIPMENT_CHECK,
    ESCALATE,
    EVALUATE_FARM,
    FETCH_FORECAST,
    INGEST_FILE,
    NIGHT_DIGEST,
    PURGE_JOBS,
    ROLLUP_DAYS,
    SEND_DELIVERIES,
    STATION_CHECK,
    SUPPLY_CHECK,
)
from budline.jobs.handlers.digest import run_night_digest
from budline.jobs.handlers.forecast import run_calibrate_sites, run_fetch_forecast
from budline.jobs.handlers.ingest import run_backfill, run_ingest_file
from budline.jobs.handlers.rollup import run_rollup_days
from budline.jobs.queue import purge_finished
from budline.jobs.worker import JobContext, Registry
from budline.retention import thin_farm


def build_registry(transports: dict[str, Transport] | None = None, send_policy: SendPolicy | None = None) -> Registry:
    reg = Registry()
    reg.register(EVALUATE_FARM)(run_evaluate_farm)
    reg.register(INGEST_FILE)(run_ingest_file)
    reg.register(STATION_CHECK)(run_station_check)
    reg.register(ESCALATE)(run_escalations)
    reg.register(SEND_DELIVERIES)(make_sender(transports or {}, send_policy))
    reg.register(PURGE_JOBS)(run_purge_jobs)
    reg.register(ROLLUP_DAYS)(run_rollup_days)
    reg.register(FETCH_FORECAST)(run_fetch_forecast)
    reg.register(NIGHT_DIGEST)(run_night_digest)
    reg.register(EQUIPMENT_CHECK)(run_equipment_check)
    reg.register(SUPPLY_CHECK)(run_supply_check)
    reg.register(BACKFILL)(run_backfill)
    reg.register(CALIBRATE_SITES)(run_calibrate_sites)
    return reg


def run_purge_jobs(ctx: JobContext) -> dict:
    """Daily housekeeping: finished jobs past their keep date, and raw readings thinned past theirs."""
    r = ctx.settings.retention
    keep = timedelta(days=int(ctx.payload.get("keep_days", r.jobs_days)))
    purged = purge_finished(ctx.session, ctx.now - keep)
    thinned = {}
    for farm_id in ctx.session.scalars(select(FarmRow.id)):
        for t in thin_farm(ctx.session, farm_id, ctx.now, r.raw_days, r.bucket_minutes):
            if t.removed:
                thinned[t.station] = t.removed
        ctx.heartbeat()
    return {"purged": purged, "thinned": thinned}


__all__ = [
    "BACKFILL",
    "CALIBRATE_SITES",
    "EQUIPMENT_CHECK",
    "ESCALATE",
    "EVALUATE_FARM",
    "FETCH_FORECAST",
    "INGEST_FILE",
    "NIGHT_DIGEST",
    "PURGE_JOBS",
    "ROLLUP_DAYS",
    "SEND_DELIVERIES",
    "STATION_CHECK",
    "SUPPLY_CHECK",
    "build_registry",
]
