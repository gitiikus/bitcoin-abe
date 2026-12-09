from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

from budline.alerts import AlertKind, Change, due_escalations, frost_signals, reconcile, station_signals
from budline.db import readings as repo
from budline.db.models import FarmRow
from budline.evaluation import evaluate_farm
from budline.ingest import IngestError, ingest_file
from budline.jobs.worker import JobContext, PermanentError, Registry
from budline.stations.health import station_health
from budline.stations.importers import read_file

EVALUATE_FARM = "evaluate_farm"
INGEST_FILE = "ingest_file"
STATION_CHECK = "station_check"
ESCALATE = "escalate_alerts"


def build_registry() -> Registry:
    reg = Registry()
    reg.register(EVALUATE_FARM)(run_evaluate_farm)
    reg.register(INGEST_FILE)(run_ingest_file)
    reg.register(STATION_CHECK)(run_station_check)
    reg.register(ESCALATE)(run_escalations)
    return reg


def _farm(ctx: JobContext) -> FarmRow:
    farm_id = ctx.payload.get("farm_id")
    farm = ctx.session.get(FarmRow, farm_id) if farm_id is not None else None
    if farm is None:
        raise PermanentError(f"farm {farm_id!r} not found")
    return farm


def run_evaluate_farm(ctx: JobContext) -> dict:
    farm = _farm(ctx)
    results = evaluate_farm(ctx.session, farm.id, ctx.now)
    assessments = [a for a, _ in results]
    outcomes = reconcile(ctx.session, farm.id, frost_signals(assessments), ctx.now, kinds=[AlertKind.FROST])
    return {
        "blocks": len(results),
        "levels": {a.block_id: a.level.label for a in assessments},
        "alerts": {o.alert.subject: o.change.value for o in outcomes if o.change is not Change.UNCHANGED},
    }


def run_station_check(ctx: JobContext) -> dict:
    farm = _farm(ctx)
    health = station_health(ctx.session, farm.id, ctx.now)
    outcomes = reconcile(ctx.session, farm.id, station_signals(health), ctx.now, kinds=[AlertKind.STATION])
    return {
        "stations": {h.code: h.status.value for h in health},
        "alerts": {o.alert.subject: o.change.value for o in outcomes if o.change is not Change.UNCHANGED},
    }


def run_escalations(ctx: JobContext) -> dict:
    farm = _farm(ctx)
    outcomes = due_escalations(ctx.session, farm.id, ctx.now)
    return {"escalated": [o.alert.subject for o in outcomes]}


def run_ingest_file(ctx: JobContext) -> dict:
    farm = _farm(ctx)
    code = ctx.payload.get("station")
    station = repo.station_by_code(ctx.session, farm.id, code) if code else None
    if station is None:
        raise PermanentError(f"station {code!r} not on farm {farm.id}")
    path = Path(ctx.payload.get("path", ""))
    if not path.is_file():
        raise PermanentError(f"no file at {path}")
    try:
        parsed, report = ingest_file(ctx.session, station, read_file(path), ZoneInfo(farm.timezone), ctx.now)
    except IngestError as exc:
        raise PermanentError(str(exc)) from None
    if report.stored:
        ctx.enqueue(EVALUATE_FARM, {"farm_id": farm.id}, dedupe_key=f"evaluate:{farm.id}", priority=50)
    return {
        "parsed": len(parsed.readings),
        "parse_errors": len(parsed.errors),
        "stored": report.stored,
        "duplicates": report.duplicates,
        "rejected": report.rejected,
    }
