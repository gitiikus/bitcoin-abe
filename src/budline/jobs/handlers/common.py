from __future__ import annotations

from budline.alerts import Change, Outcome
from budline.db.models import FarmRow
from budline.jobs.worker import JobContext, PermanentError

EVALUATE_FARM = "evaluate_farm"
INGEST_FILE = "ingest_file"
STATION_CHECK = "station_check"
ESCALATE = "escalate_alerts"
SEND_DELIVERIES = "send_deliveries"
PURGE_JOBS = "purge_jobs"
ROLLUP_DAYS = "rollup_days"
FETCH_FORECAST = "fetch_forecast"
NIGHT_DIGEST = "night_digest"
EQUIPMENT_CHECK = "equipment_check"
SUPPLY_CHECK = "supply_check"
BACKFILL = "backfill"
CALIBRATE_SITES = "calibrate_sites"


def farm_of(ctx: JobContext) -> FarmRow:
    farm_id = ctx.payload.get("farm_id")
    farm = ctx.session.get(FarmRow, farm_id) if farm_id is not None else None
    if farm is None:
        raise PermanentError(f"farm {farm_id!r} not found")
    return farm


def changes(outcomes: list[Outcome]) -> dict[str, str]:
    return {o.alert.subject: o.change.value for o in outcomes if o.change is not Change.UNCHANGED}


def kick_sender(ctx: JobContext) -> None:
    ctx.enqueue(SEND_DELIVERIES, {}, dedupe_key="send", priority=10)
