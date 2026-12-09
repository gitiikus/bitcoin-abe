from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, field_validator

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
