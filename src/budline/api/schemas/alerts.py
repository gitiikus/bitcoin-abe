from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator

from budline.api.schemas.farms import _level_label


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
