from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from budline import __version__
from budline.api import metrics
from budline.api.metrics import RequestCounter
from budline.api.routers import (
    admin,
    alerts,
    controllers,
    farms,
    hooks,
    offsets,
    operations,
    readings,
    reports,
    supplies,
)
from budline.auth import Forbidden
from budline.cache import RateLimiter, TtlCache
from budline.config import Settings, get_settings
from budline.db import Database
from budline.operations import Conflict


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
    app.state.requests = RequestCounter()

    @app.middleware("http")
    async def _count(request: Request, call_next):
        response = await call_next(request)
        route = request.scope.get("route")
        app.state.requests.add(getattr(route, "path", "unmatched"), response.status_code)
        return response

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(Conflict)
    async def _conflict(request: Request, exc: Conflict):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(LookupError)
    async def _missing(request: Request, exc: LookupError):
        return JSONResponse({"detail": str(exc.args[0]) if exc.args else "not found"}, status_code=404)

    @app.get("/health", tags=["meta"])
    def health():
        return {"ok": True, "version": __version__}

    app.include_router(farms.router)
    app.include_router(readings.router)
    app.include_router(readings.calibration_router)
    app.include_router(alerts.router)
    app.include_router(operations.router)
    app.include_router(hooks.router)
    app.include_router(reports.router)
    app.include_router(admin.router)
    app.include_router(controllers.router)
    app.include_router(supplies.router)
    app.include_router(offsets.router)
    app.include_router(metrics.router)
    return app
