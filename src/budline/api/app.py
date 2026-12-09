from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from budline import __version__
from budline.api import metrics, middleware
from budline.api.routers import (
    admin,
    alerts,
    controllers,
    farm_file,
    farms,
    hooks,
    offsets,
    operations,
    planning,
    readings,
    replay,
    reports,
    scouting,
    session,
    supplies,
)
from budline.cache import RateLimiter, TtlCache
from budline.config import Settings, get_settings
from budline.db import Database

STATIC = Path(__file__).parent / "static"


def create_app(
    settings: Settings | None = None,
    db: Database | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    problems = settings.check_production()
    if problems:
        raise RuntimeError("refusing to start: " + "; ".join(problems))
    app = FastAPI(title="budline", version=__version__)
    app.state.settings = settings
    app.state.db = db or Database.from_settings(settings)
    app.state.clock = clock or (lambda: datetime.now(UTC))
    app.state.cache = TtlCache(ttl_s=settings.api.cache_seconds)
    app.state.push_limiter = RateLimiter(settings.api.push_per_minute / 60.0, settings.api.push_burst)
    middleware.install(app)

    @app.get("/health", tags=["meta"])
    def health():
        return {"ok": True, "version": __version__}

    for module in (farms, readings, alerts, operations, scouting, hooks, reports, admin, controllers, supplies,
                   offsets, metrics, planning, session, farm_file, replay):
        app.include_router(module.router)
    app.include_router(readings.calibration_router)
    app.mount("/dashboard", StaticFiles(directory=STATIC, html=True), name="dashboard")
    return app
