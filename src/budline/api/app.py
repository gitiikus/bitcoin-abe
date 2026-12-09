from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from budline import __version__
from budline.api.routers import alerts, farms, readings
from budline.auth import Forbidden
from budline.config import Settings, get_settings
from budline.db import Database


def create_app(
    settings: Settings | None = None,
    db: Database | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="budline", version=__version__)
    app.state.settings = settings
    app.state.db = db or Database.from_settings(settings)
    app.state.clock = clock or (lambda: datetime.now(UTC))

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.get("/health", tags=["meta"])
    def health():
        return {"ok": True, "version": __version__}

    app.include_router(farms.router)
    app.include_router(readings.router)
    app.include_router(alerts.router)
    return app
