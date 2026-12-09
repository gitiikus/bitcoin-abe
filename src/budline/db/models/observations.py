from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, Date, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from budline.db.models.base import Base, utcnow


class ReadingRow(Base):
    __tablename__ = "readings"
    __table_args__ = (
        UniqueConstraint("station_id", "observed_at"),
        Index("ix_readings_station_time", "station_id", "observed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("stations.id", ondelete="CASCADE"))
    observed_at: Mapped[datetime]
    air_temp_c: Mapped[float | None] = mapped_column(Float)
    rh_pct: Mapped[float | None] = mapped_column(Float)
    dew_point_c: Mapped[float | None] = mapped_column(Float)
    wind_speed_mps: Mapped[float | None] = mapped_column(Float)
    wind_dir_deg: Mapped[float | None] = mapped_column(Float)
    upper_temp_c: Mapped[float | None] = mapped_column(Float)
    leaf_wetness: Mapped[float | None] = mapped_column(Float)
    battery_v: Mapped[float | None] = mapped_column(Float)
    flags: Mapped[str] = mapped_column(String(120), default="")
    source: Mapped[str] = mapped_column(String(24), default="push")
    ingested_at: Mapped[datetime] = mapped_column(default=utcnow)


class QcIssueRow(Base):
    __tablename__ = "qc_issues"

    id: Mapped[int] = mapped_column(primary_key=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("stations.id", ondelete="CASCADE"), index=True)
    observed_at: Mapped[datetime]
    field: Mapped[str] = mapped_column(String(32))
    code: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(8))
    detail: Mapped[str] = mapped_column(Text, default="")


class AssessmentRow(Base):
    __tablename__ = "assessments"
    __table_args__ = (Index("ix_assessments_block_time", "block_id", "evaluated_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    block_id: Mapped[int] = mapped_column(ForeignKey("blocks.id", ondelete="CASCADE"))
    evaluated_at: Mapped[datetime]
    level: Mapped[int] = mapped_column(Integer)
    canopy_temp_c: Mapped[float | None] = mapped_column(Float)
    t10_c: Mapped[float] = mapped_column(Float)
    projected_min_c: Mapped[float | None] = mapped_column(Float)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class StationDayRow(Base):
    __tablename__ = "station_days"
    __table_args__ = (UniqueConstraint("station_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("stations.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date)
    tmin_c: Mapped[float | None] = mapped_column(Float)
    tmax_c: Mapped[float | None] = mapped_column(Float)
    tmean_c: Mapped[float | None] = mapped_column(Float)
    samples: Mapped[int] = mapped_column(Integer, default=0)
    coverage: Mapped[float] = mapped_column(Float, default=0.0)
    chill_hours: Mapped[float] = mapped_column(Float, default=0.0)
    utah_units: Mapped[float] = mapped_column(Float, default=0.0)
    computed_at: Mapped[datetime] = mapped_column(default=utcnow)


class ForecastSnapshotRow(Base):
    __tablename__ = "forecast_snapshots"
    __table_args__ = (Index("ix_forecast_farm_time", "farm_id", "fetched_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    farm_id: Mapped[int] = mapped_column(ForeignKey("farms.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(24))
    fetched_at: Mapped[datetime]
    source: Mapped[str] = mapped_column(String(300))
    points: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)


class CalibrationRow(Base):
    __tablename__ = "calibrations"
    __table_args__ = (Index("ix_calibrations_station_field", "station_id", "field", "effective_from"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("stations.id", ondelete="CASCADE"))
    field: Mapped[str] = mapped_column(String(32))
    offset: Mapped[float] = mapped_column(Float)
    effective_from: Mapped[datetime]
    note: Mapped[str | None] = mapped_column(String(200))
    set_by: Mapped[str] = mapped_column(String(160))


class DamageSampleRow(Base):
    __tablename__ = "damage_samples"
    __table_args__ = (Index("ix_damage_block_night", "block_id", "night_of"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    block_id: Mapped[int] = mapped_column(ForeignKey("blocks.id", ondelete="CASCADE"))
    night_of: Mapped[date] = mapped_column(Date)
    sampled_at: Mapped[datetime]
    stage: Mapped[str] = mapped_column(String(32))
    buds_cut: Mapped[int] = mapped_column(Integer)
    buds_dead: Mapped[int] = mapped_column(Integer)
    observer: Mapped[str] = mapped_column(String(160))
    note: Mapped[str | None] = mapped_column(Text)
