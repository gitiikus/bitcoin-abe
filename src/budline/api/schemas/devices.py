from __future__ import annotations

from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class TelemetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reported_at: AwareDatetime
    running: bool
    rpm: float | None = Field(None, ge=0, le=5000)
    fuel_pct: float | None = Field(None, ge=0, le=100)
    engine_temp_c: float | None = Field(None, ge=-40, le=200)
    pressure_kpa: float | None = Field(None, ge=0, le=2000)
    fault: str | None = Field(None, max_length=80)


class TelemetryBatch(BaseModel):
    reports: list[TelemetryIn] = Field(min_length=1, max_length=500)


class TelemetryOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    stored: int
    out_of_order: int
    run: str
    notes: list[str]


class PendingCommand(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    action: str
    expires_at: datetime


class AckIn(BaseModel):
    ok: bool
    detail: str | None = Field(None, max_length=200)
