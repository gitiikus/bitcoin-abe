from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from budline.jobs.handlers.common import farm_of, kick_sender
from budline.jobs.worker import JobContext
from budline.reports.digest import queue_digest
from budline.solar import frost_night


def run_night_digest(ctx: JobContext) -> dict:
    """Summarise the night that ended this morning, local time."""
    farm = farm_of(ctx)
    today = ctx.now.astimezone(ZoneInfo(farm.timezone)).date()
    night = frost_night(today - timedelta(days=1), farm.lat, farm.lon)
    if ctx.now < night.sunrise:
        return {"skipped": "night not over yet"}
    queued = queue_digest(ctx.session, farm.id, night, ctx.now)
    if queued:
        kick_sender(ctx)
    return {"night": night.evening.isoformat(), "queued": len(queued)}
