from __future__ import annotations

import logging
from collections import Counter

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from budline import logs
from budline.auth import Forbidden
from budline.operations import Conflict

access = logging.getLogger("budline.api.access")

REQUEST_ID_HEADER = "X-Request-ID"

ERROR_STATUS: tuple[tuple[type[Exception], int], ...] = ((Forbidden, 403), (Conflict, 409), (LookupError, 404))


class RequestCounter:
    def __init__(self) -> None:
        self.by_route: Counter[tuple[str, int]] = Counter()
        self.seconds: dict[str, float] = {}

    def add(self, route: str, status: int, seconds: float = 0.0) -> None:
        self.by_route[(route, status)] += 1
        self.seconds[route] = self.seconds.get(route, 0.0) + seconds


def route_of(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", "unmatched")


def install(app: FastAPI) -> None:
    """Request ids, one access line per request, per-route counts, and the domain errors as HTTP codes."""
    app.state.requests = RequestCounter()

    @app.middleware("http")
    async def _observe(request: Request, call_next):
        rid = logs.accept_request_id(request.headers.get(REQUEST_ID_HEADER))
        timer = logs.Timer()
        with logs.bound(logs.request_id, rid):
            response = await call_next(request)
            route = route_of(request)
            app.state.requests.add(route, response.status_code, timer.ms / 1000.0)
            principal = getattr(request.state, "principal", None)
            extra = {"method": request.method, "route": route, "status": response.status_code,
                     "duration_ms": timer.ms}
            if principal is not None:
                extra["principal"] = principal.label
            access.info("%s %s %s", request.method, route, response.status_code, extra=extra)
        response.headers[REQUEST_ID_HEADER] = rid
        return response

    for exc_type, code in ERROR_STATUS:
        app.add_exception_handler(exc_type, _handler(code))


def _handler(code: int):
    async def handle(request: Request, exc: Exception) -> JSONResponse:
        detail = str(exc.args[0]) if isinstance(exc, LookupError) and exc.args else str(exc)
        return JSONResponse({"detail": detail or "not found"}, status_code=code)

    return handle
