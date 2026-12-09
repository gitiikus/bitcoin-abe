from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

from budline.db import readings as repo
from budline.ingest import IngestError, backfill, ingest_file, parse_file
from budline.jobs.handlers.common import EVALUATE_FARM, farm_of
from budline.jobs.worker import JobContext, PermanentError
from budline.rollups import rollup_station
from budline.stations.importers import read_file


def _station_and_file(ctx: JobContext):
    farm = farm_of(ctx)
    code = ctx.payload.get("station")
    station = repo.station_by_code(ctx.session, farm.id, code) if code else None
    if station is None:
        raise PermanentError(f"station {code!r} not on farm {farm.id}")
    path = Path(ctx.payload.get("path", ""))
    if not path.is_file():
        raise PermanentError(f"no file at {path}")
    return farm, station, read_file(path)


def run_ingest_file(ctx: JobContext) -> dict:
    farm, station, text = _station_and_file(ctx)
    try:
        parsed, report = ingest_file(ctx.session, station, text, ZoneInfo(farm.timezone), ctx.now)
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


def run_backfill(ctx: JobContext) -> dict:
    """A past season from a logger dump: chunked ingest, then rebuild the touched days."""
    farm, station, text = _station_and_file(ctx)
    tz = ZoneInfo(farm.timezone)
    try:
        parsed, _ = parse_file(station, text, tz)
    except IngestError as exc:
        raise PermanentError(str(exc)) from None
    done = backfill(ctx.session, station, parsed.readings, tz, ctx.now,
                    chunk=int(ctx.payload.get("chunk", 2000)), on_chunk=lambda _: ctx.heartbeat())
    if done.days:
        rollup_station(ctx.session, station, tz, min(done.days), max(done.days))
    return {
        "chunks": done.chunks,
        "stored": done.totals.stored,
        "duplicates": done.totals.duplicates,
        "rejected": done.totals.rejected,
        "days": len(done.days),
        "parse_errors": len(parsed.errors),
    }
