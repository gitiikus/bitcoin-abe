from __future__ import annotations

from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class FarmOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    timezone: str
    lat: float
    lon: float


class LatestAssessment(BaseModel):
    evaluated_at: datetime
    level: str
    canopy_temp_c: float | None
    t10_c: float
    projected_min_c: float | None
    stage: str | None = None
    decisions: dict[str, dict] = {}


class BlockOut(BaseModel):
    code: str
    name: str
    crop: str
    variety: str | None
    area_ha: float
    stations: list[str]
    equipment: list[str]
    latest: LatestAssessment | None = None


class StationHealthOut(BaseModel):
    code: str
    status: str
    last_seen_at: datetime | None
    minutes_silent: int | None
    battery_v: float | None
    issues_24h: int
    rejects_24h: int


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
    model_config = ConfigDict(extra="ignore")

    flags: list[str] = []


class IngestOut(BaseModel):
    received: int
    stored: int
    duplicates: int
    rejected: int
    partial: int
    issues: dict[str, int]


class AlertOut(BaseModel):
    id: int
    subject: str
    kind: str
    level: str
    peak_level: str
    opened_at: datetime
    updated_at: datetime
    acknowledged_at: datetime | None
    acknowledged_by: str | None
    resolved_at: datetime | None
    summary: str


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
