from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class RunOut(BaseModel):
    id: int
    equipment: str
    started_at: datetime
    stopped_at: datetime | None
    started_by: str
    stop_reason: str | None


class StopIn(BaseModel):
    reason: str | None = Field(None, max_length=200)


class ServiceIn(BaseModel):
    out_of_service: bool


class StageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: str
    progress: float = Field(0.0, ge=0.0, le=1.0)
    observed_at: AwareDatetime | None = None
    note: str | None = Field(None, max_length=500)


class StageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    stage: str
    progress: float
    observed_at: datetime
    source: str
    observer: str | None
    note: str | None


class CommandIn(BaseModel):
    action: Literal["start", "stop"]
    reason: str | None = Field(None, max_length=200)


class CommandOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    action: str
    status: str
    requested_by: str
    requested_at: datetime
    expires_at: datetime
    reason: str | None


class DamageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    night_of: date
    stage: str
    buds_cut: int = Field(gt=0, le=5000)
    buds_dead: int = Field(ge=0)
    note: str | None = Field(None, max_length=500)


class ComparisonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    night_of: date
    stage: str
    min_canopy_c: float | None
    expected_kill: float | None
    observed_kill: float
    buds_cut: int
    surprise: float | None


class DamageOut(BaseModel):
    nights: list[ComparisonOut]
    shift_c: float | None
    verdict: str | None
