from __future__ import annotations

from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


class ReadingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observed_at: AwareDatetime
    air_temp_c: float | None = None
    rh_pct: float | None = None
    dew_point_c: float | None = None
    wind_speed_mps: float | None = None
    wind_dir_deg: float | None = None
    upper_temp_c: float | None = None
    leaf_wetness: float | None = None
    battery_v: float | None = None


class ReadingBatch(BaseModel):
    readings: list[ReadingIn] = Field(min_length=1, max_length=2000)


class ReadingOut(ReadingIn):
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    flags: list[str] = []

    @field_validator("flags", mode="before")
    @classmethod
    def _sorted(cls, v):
        return sorted(v)


class IngestOut(BaseModel):
    received: int
    stored: int
    duplicates: int
    rejected: int
    partial: int
    issues: dict[str, int]


class CalibrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    offset: float
    effective_from: AwareDatetime | None = None
    note: str | None = Field(None, max_length=200)


class CalibrationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    field: str
    offset: float
    effective_from: datetime
    note: str | None
    set_by: str
