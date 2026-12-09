from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

from budline.db import readings as repo
from budline.ingest import IngestError, ingest_file
from budline.jobs.handlers.common import EVALUATE_FARM, farm_of
from budline.jobs.worker import JobContext, PermanentError
from budline.stations.importers import read_file


def run_ingest_file(ctx: JobContext) -> dict:
    farm = farm_of(ctx)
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
