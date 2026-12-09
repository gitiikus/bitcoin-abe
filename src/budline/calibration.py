from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline import audit
from budline.db.models import CalibrationRow, StationRow
from budline.stations.fields import FIELDS
from budline.stations.readings import Reading, ReadingFlag

MAX_OFFSET = {"air_temp_c": 3.0, "upper_temp_c": 3.0, "dew_point_c": 3.0, "rh_pct": 10.0, "wind_speed_mps": 1.0}


class Calibrations:
    """Offsets per field over time for one station. Sorted so lookups by timestamp are cheap."""

    def __init__(self, rows: Iterable[CalibrationRow]) -> None:
        self._by_field: dict[str, tuple[list[datetime], list[float]]] = {}
        for r in sorted(rows, key=lambda x: (x.field, x.effective_from)):
            times, offsets = self._by_field.setdefault(r.field, ([], []))
            times.append(r.effective_from)
            offsets.append(r.offset)

    def __bool__(self) -> bool:
        return bool(self._by_field)

    def offset(self, field: str, at: datetime) -> float:
        times, offsets = self._by_field.get(field, ([], []))
        i = bisect.bisect_right(times, at) - 1
        return offsets[i] if i >= 0 else 0.0

    def apply(self, reading: Reading) -> Reading:
        changes = {}
        for name in self._by_field:
            value = getattr(reading, name)
            off = self.offset(name, reading.observed_at)
            if value is not None and off:
                changes[name] = value + off
        if not changes:
            return reading
        return replace(reading, **changes).with_flags(ReadingFlag.CALIBRATED)


def for_station(session: Session, station: StationRow) -> Calibrations:
    return Calibrations(session.scalars(select(CalibrationRow).where(CalibrationRow.station_id == station.id)))


def set_offset(
    session: Session, station: StationRow, field: str, offset: float, effective_from: datetime, who: str,
    note: str | None = None,
) -> CalibrationRow:
    if field not in FIELDS or field not in MAX_OFFSET:
        raise ValueError(f"{field} cannot be calibrated")
    if abs(offset) > MAX_OFFSET[field]:
        raise ValueError(f"an offset of {offset:g} on {field} is a broken sensor, not a calibration")
    row = CalibrationRow(station_id=station.id, field=field, offset=offset, effective_from=effective_from,
                         note=note, set_by=who)
    session.add(row)
    session.flush()
    audit.record(session, effective_from, who, "station.calibrate", f"station:{station.code}", station.farm_id,
                 field=field, offset=offset, note=note)
    return row
