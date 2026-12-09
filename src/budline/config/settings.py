from __future__ import annotations

import tomllib
from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict


class DatabaseSettings(BaseModel):
    url: str = "sqlite:///budline.sqlite3"
    echo: bool = False
    pool_size: int = Field(5, ge=1, le=100)


class WorkerSettings(BaseModel):
    poll_seconds: float = Field(2.0, gt=0)
    max_attempts: int = Field(5, ge=1)
    backoff_base_seconds: float = Field(15.0, gt=0)
    lease_seconds: int = Field(120, ge=10)


class QcSettings(BaseModel):
    low_battery_v: float = Field(11.6, gt=0)
    step_window_minutes: int = Field(20, ge=1)
    max_future_skew_minutes: int = Field(10, ge=0)
    offline_minutes: int = Field(180, ge=1)
    overrides: dict[str, dict[str, float]] = {}


class PriceSettings(BaseModel):
    diesel_per_l: float = Field(0.0, ge=0)
    propane_per_kg: float = Field(0.0, ge=0)
    kwh: float = Field(0.0, ge=0)
    water_per_m3: float = Field(0.0, ge=0)
    currency: str = "USD"


class AlertSettings(BaseModel):
    sms_gateway_url: str | None = None
    sms_api_key: str | None = None
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_from: str = "frost@localhost"
    inbound_secret: str | None = None
    escalate_after_minutes: int = Field(10, ge=1)
    quiet_start: time | None = None
    quiet_end: time | None = None
    quiet_bypass_level: int = Field(3, ge=1, le=4)
    max_send_attempts: int = Field(4, ge=1)
    per_address_limit: int = Field(6, ge=1)

    @model_validator(mode="after")
    def _quiet_pair(self) -> AlertSettings:
        if (self.quiet_start is None) != (self.quiet_end is None):
            raise ValueError("set both quiet_start and quiet_end, or neither")
        if self.quiet_start is not None and self.quiet_start == self.quiet_end:
            raise ValueError("quiet window has no length")
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BUDLINE_", env_nested_delimiter="__", extra="ignore")

    environment: Literal["dev", "test", "prod"] = "dev"
    farm_file: Path | None = None
    timezone: str = "UTC"
    display_units: Literal["C", "F"] = "C"
    secret_key: str = "change-me"
    stale_station_minutes: int = Field(20, ge=1)
    database: DatabaseSettings = DatabaseSettings()
    worker: WorkerSettings = WorkerSettings()
    qc: QcSettings = QcSettings()
    prices: PriceSettings = PriceSettings()
    alerts: AlertSettings = AlertSettings()

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown timezone {v!r}") from None
        return v

    def check_production(self) -> list[str]:
        problems = []
        if self.environment != "prod":
            return problems
        if self.secret_key == "change-me" or len(self.secret_key) < 24:
            problems.append("secret_key must be set to something long in prod")
        if self.database.url.startswith("sqlite:///") and "memory" in self.database.url:
            problems.append("in-memory database in prod")
        return problems

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return init_settings, env_settings, dotenv_settings, file_secret_settings


def load_settings(path: str | Path | None = None, **overrides: Any) -> Settings:
    """File values first, environment on top, explicit overrides last."""
    data: dict[str, Any] = {}
    if path is not None:
        with open(path, "rb") as fh:
            data = tomllib.load(fh).get("budline", {})
    env_only = Settings()
    merged = _deep_merge(data, _explicit_env(env_only))
    merged = _deep_merge(merged, overrides)
    return Settings(**merged)


def _explicit_env(env_settings: Settings) -> dict[str, Any]:
    return env_settings.model_dump(exclude_unset=True)


def _deep_merge(base: dict[str, Any], top: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in top.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    import os

    return load_settings(os.environ.get("BUDLINE_CONFIG"))
