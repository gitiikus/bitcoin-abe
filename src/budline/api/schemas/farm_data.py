from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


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
