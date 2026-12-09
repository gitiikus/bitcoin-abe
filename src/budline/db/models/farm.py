from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Float, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from budline.db.models.base import Base, utcnow


class FarmRow(Base):
    __tablename__ = "farms"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    forecast_url: Mapped[str | None] = mapped_column(String(300))
    auto_control: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    stations: Mapped[list[StationRow]] = relationship(back_populates="farm", cascade="all, delete-orphan")
    blocks: Mapped[list[BlockRow]] = relationship(back_populates="farm", cascade="all, delete-orphan")


class StationRow(Base):
    __tablename__ = "stations"
    __table_args__ = (UniqueConstraint("farm_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    farm_id: Mapped[int] = mapped_column(ForeignKey("farms.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(String(64))
    format: Mapped[str] = mapped_column(String(16), default="push")
    upper_column: Mapped[str | None] = mapped_column(String(64))
    elevation_m: Mapped[float] = mapped_column(Float, default=0.0)
    canopy_height_m: Mapped[float] = mapped_column(Float, default=1.5)
    upper_height_m: Mapped[float] = mapped_column(Float, default=10.0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen_at: Mapped[datetime | None]
    site_formula: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    farm: Mapped[FarmRow] = relationship(back_populates="stations")


class BlockRow(Base):
    __tablename__ = "blocks"
    __table_args__ = (UniqueConstraint("farm_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    farm_id: Mapped[int] = mapped_column(ForeignKey("farms.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(120))
    crop: Mapped[str] = mapped_column(String(32))
    variety: Mapped[str | None] = mapped_column(String(64))
    area_ha: Mapped[float] = mapped_column(Float)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    elevation_m: Mapped[float] = mapped_column(Float, default=0.0)
    cold_offset_c: Mapped[float] = mapped_column(Float, default=0.0)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)

    farm: Mapped[FarmRow] = relationship(back_populates="blocks")
    links: Mapped[list[BlockStationRow]] = relationship(back_populates="block", cascade="all, delete-orphan")
    equipment: Mapped[list[EquipmentRow]] = relationship(back_populates="block", cascade="all, delete-orphan")


class BlockStationRow(Base):
    __tablename__ = "block_stations"

    block_id: Mapped[int] = mapped_column(ForeignKey("blocks.id", ondelete="CASCADE"), primary_key=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("stations.id", ondelete="CASCADE"), primary_key=True)
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    offset_c: Mapped[float] = mapped_column(Float, default=0.0)

    block: Mapped[BlockRow] = relationship(back_populates="links")
    station: Mapped[StationRow] = relationship()


class EquipmentRow(Base):
    __tablename__ = "equipment"
    __table_args__ = (UniqueConstraint("block_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    block_id: Mapped[int] = mapped_column(ForeignKey("blocks.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(24))
    spec: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    supply: Mapped[str | None] = mapped_column(String(64))
    out_of_service: Mapped[bool] = mapped_column(Boolean, default=False)
    retired_at: Mapped[datetime | None]
    controller_id: Mapped[str | None] = mapped_column(String(64), unique=True)

    block: Mapped[BlockRow] = relationship(back_populates="equipment")
    runs: Mapped[list[EquipmentRunRow]] = relationship(back_populates="equipment", cascade="all, delete-orphan")


class EquipmentRunRow(Base):
    __tablename__ = "equipment_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    equipment_id: Mapped[int] = mapped_column(ForeignKey("equipment.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime]
    stopped_at: Mapped[datetime | None]
    started_by: Mapped[str] = mapped_column(String(64), default="system")
    stop_reason: Mapped[str | None] = mapped_column(String(200))

    equipment: Mapped[EquipmentRow] = relationship(back_populates="runs")

    @property
    def open(self) -> bool:
        return self.stopped_at is None


class StageObservationRow(Base):
    __tablename__ = "stage_observations"

    id: Mapped[int] = mapped_column(primary_key=True)
    block_id: Mapped[int] = mapped_column(ForeignKey("blocks.id", ondelete="CASCADE"), index=True)
    stage: Mapped[str] = mapped_column(String(32))
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    observed_at: Mapped[datetime]
    source: Mapped[str] = mapped_column(String(16), default="scout")
    observer: Mapped[str | None] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text)
