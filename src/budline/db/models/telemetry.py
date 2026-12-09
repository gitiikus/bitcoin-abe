from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Float, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from budline.db.models.base import Base


class TelemetryRow(Base):
    __tablename__ = "equipment_telemetry"
    __table_args__ = (Index("ix_telemetry_equipment_time", "equipment_id", "reported_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    equipment_id: Mapped[int] = mapped_column(ForeignKey("equipment.id", ondelete="CASCADE"))
    reported_at: Mapped[datetime]
    running: Mapped[bool] = mapped_column(Boolean)
    rpm: Mapped[float | None] = mapped_column(Float)
    fuel_pct: Mapped[float | None] = mapped_column(Float)
    engine_temp_c: Mapped[float | None] = mapped_column(Float)
    pressure_kpa: Mapped[float | None] = mapped_column(Float)
    fault: Mapped[str | None] = mapped_column(String(80))
