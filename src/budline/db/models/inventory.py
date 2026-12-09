from __future__ import annotations

from datetime import datetime

from sqlalchemy import Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from budline.db.models.base import Base


class SupplyRow(Base):
    """A fuel tank or a pond: something that runs down while equipment runs."""

    __tablename__ = "supplies"
    __table_args__ = (UniqueConstraint("farm_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    farm_id: Mapped[int] = mapped_column(ForeignKey("farms.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(12))
    unit: Mapped[str] = mapped_column(String(4))
    capacity: Mapped[float] = mapped_column(Float)
    low_mark: Mapped[float] = mapped_column(Float, default=0.0)


class SupplyEventRow(Base):
    __tablename__ = "supply_events"
    __table_args__ = (Index("ix_supply_events_time", "supply_id", "at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    supply_id: Mapped[int] = mapped_column(ForeignKey("supplies.id", ondelete="CASCADE"))
    at: Mapped[datetime]
    kind: Mapped[str] = mapped_column(String(12))
    amount: Mapped[float] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(String(200))
    by: Mapped[str] = mapped_column(String(160))
