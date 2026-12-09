from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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
