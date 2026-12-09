from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from budline.engine import RiskLevel


class FarmOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    timezone: str
    lat: float
    lon: float


def _level_label(v):
    return RiskLevel(v).label if isinstance(v, int) else v


class LatestAssessment(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    evaluated_at: datetime
    level: str
    canopy_temp_c: float | None
    t10_c: float
    projected_min_c: float | None
    stage: str | None = None
    decisions: dict[str, dict] = {}

    _labels = field_validator("level", mode="before")(_level_label)

    @classmethod
    def from_row(cls, row) -> LatestAssessment:
        payload = row.payload or {}
        return cls.model_validate(
            {
                **{k: getattr(row, k) for k in ("evaluated_at", "level", "canopy_temp_c", "t10_c", "projected_min_c")},
                "stage": payload.get("stage"),
                "decisions": payload.get("decisions", {}),
            }
        )


class BlockOut(BaseModel):
    code: str
    name: str
    crop: str
    variety: str | None
    area_ha: float
    stations: list[str]
    equipment: list[str]
    latest: LatestAssessment | None = None

    @classmethod
    def from_block(cls, b, latest: LatestAssessment | None) -> BlockOut:
        return cls(code=b.block_id, name=b.name, crop=b.crop, variety=b.variety, area_ha=b.area_ha,
                   stations=[s.station_id for s in b.stations], equipment=b.equipment_ids, latest=latest)


class StationHealthOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    status: str
    last_seen_at: datetime | None
    minutes_silent: int | None
    battery_v: float | None
    issues_24h: int
    rejects_24h: int

    @field_validator("status", mode="before")
    @classmethod
    def _enum_value(cls, v):
        return v.value if isinstance(v, Enum) else v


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


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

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

    _labels = field_validator("level", "peak_level", mode="before")(_level_label)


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


class ContactIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    phone: str | None = Field(None, pattern=r"^\+?[0-9 ()\-]{7,20}$")
    email: str | None = Field(None, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    tier: int = Field(1, ge=1, le=5)
    min_level: int = Field(2, ge=1, le=4)
    blocks: list[str] = []
    active: bool = True
    language: Literal["en", "es"] = "en"
    units: Literal["C", "F"] = "C"
    webhook_url: str | None = Field(None, pattern=r"^https?://\S+$", max_length=300)
    wants_digest: bool = False


class ContactOut(ContactIn):
    model_config = ConfigDict(from_attributes=True, extra="ignore")

    id: int


class MemberIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    role: str
    blocks: list[str] = []


class MemberOut(BaseModel):
    email: str
    name: str
    role: str
    blocks: list[str]


class IssuedTokenOut(BaseModel):
    id: int
    label: str
    token: str


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    at: datetime
    actor: str
    action: str
    target: str
    detail: dict


class DeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    channel: str
    address: str
    status: str
    attempts: int
    created_at: datetime
    sent_at: datetime | None
    error: str | None


class AlertDetailOut(AlertOut):
    facts: dict = {}
    deliveries: list[DeliveryOut] = []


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


class LevelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    kind: str
    unit: str
    capacity: float
    on_hand: float
    pct: float
    low: bool
    counted_at: datetime | None

    @field_validator("on_hand", "pct")
    @classmethod
    def _tenths(cls, v: float) -> float:
        return round(v, 1)


class EventIn(BaseModel):
    kind: Literal["count", "delivery", "draw"]
    amount: float = Field(ge=0)
    at: AwareDatetime | None = None
    note: str | None = Field(None, max_length=200)


class SuggestionOut(BaseModel):
    probe: str
    reference: str
    nights: int
    pairs: int
    mean_c: float
    cold_hours_mean_c: float
    sd_c: float
    suggested_c: float
    confident: bool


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
