from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import IO, Any

request_id: ContextVar[str | None] = ContextVar("budline_request_id", default=None)
job_id: ContextVar[int | None] = ContextVar("budline_job_id", default=None)

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_STANDARD = set(vars(logging.LogRecord("x", 0, "x", 0, "x", None, None))) | {"message", "asctime", "taskName"}
_HANDLER_TAG = "_budline_handler"


def new_request_id() -> str:
    return uuid.uuid4().hex


def accept_request_id(incoming: str | None) -> str:
    """Keep a caller's id if it looks like an id, otherwise mint one. Never echo junk into our logs."""
    if incoming and _SAFE_ID.match(incoming):
        return incoming
    return new_request_id()


def extras(record: logging.LogRecord) -> dict[str, Any]:
    return {k: v for k, v in vars(record).items() if k not in _STANDARD and not k.startswith("_")}


def _context() -> dict[str, Any]:
    out: dict[str, Any] = {}
    if request_id.get() is not None:
        out["request_id"] = request_id.get()
    if job_id.get() is not None:
        out["job_id"] = job_id.get()
    return out


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ts, level, logger, msg, the ids in context, then any extra= fields."""

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        out.update(_context())
        out.update(extras(record))
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


class PlainFormatter(logging.Formatter):
    """For a terminal: the message, then key=value pairs, ids first."""

    def format(self, record: logging.LogRecord) -> str:
        pairs = {**_context(), **extras(record)}
        line = f"{record.levelname.lower():7} {record.name}: {record.getMessage()}"
        if pairs:
            line += "  " + " ".join(f"{k}={v}" for k, v in pairs.items())
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


def configure(settings, stream: IO[str] | None = None) -> logging.Handler:
    """Install one handler on the budline logger tree. Safe to call again; it replaces its own handler."""
    cfg = settings.logging
    root = logging.getLogger("budline")
    for h in list(root.handlers):
        if getattr(h, _HANDLER_TAG, False):
            root.removeHandler(h)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter() if cfg.json_lines else PlainFormatter())
    setattr(handler, _HANDLER_TAG, True)
    root.addHandler(handler)
    root.setLevel(cfg.level.upper())
    root.propagate = cfg.propagate
    return handler


@contextmanager
def bound(var: ContextVar, value) -> Iterator[None]:
    token = var.set(value)
    try:
        yield
    finally:
        var.reset(token)


class Timer:
    def __init__(self) -> None:
        self.start = time.perf_counter()

    @property
    def ms(self) -> float:
        return round((time.perf_counter() - self.start) * 1000.0, 1)
