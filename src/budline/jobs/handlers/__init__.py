from __future__ import annotations

from datetime import timedelta

from budline.alerts.channels import Transport
from budline.alerts.sender import SendPolicy
from budline.jobs.handlers.alerting import (
    make_sender,
    run_equipment_check,
    run_escalations,
    run_evaluate_farm,
    run_station_check,
    run_supply_check,
)
from budline.jobs.handlers.common import (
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
from budline.jobs.handlers.forecast import run_fetch_forecast
from budline.jobs.handlers.ingest import run_ingest_file
from budline.jobs.handlers.rollup import run_rollup_days
from budline.jobs.queue import purge_finished
from budline.jobs.worker import JobContext, Registry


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
    return reg


def run_purge_jobs(ctx: JobContext) -> dict:
    keep = timedelta(days=int(ctx.payload.get("keep_days", 14)))
    return {"purged": purge_finished(ctx.session, ctx.now - keep)}


__all__ = [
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
