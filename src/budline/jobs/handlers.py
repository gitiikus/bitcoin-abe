from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

from budline.db import readings as repo
from budline.db.models import FarmRow
from budline.evaluation import evaluate_farm
from budline.ingest import IngestError, ingest_file
from budline.jobs.worker import JobContext, PermanentError, Registry
from budline.stations.importers import read_file

EVALUATE_FARM = "evaluate_farm"
INGEST_FILE = "ingest_file"


def build_registry() -> Registry:
    reg = Registry()
    reg.register(EVALUATE_FARM)(run_evaluate_farm)
    reg.register(INGEST_FILE)(run_ingest_file)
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
    levels = {a.block_id: a.level.label for a, _ in results}
    return {"blocks": len(results), "levels": levels}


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
