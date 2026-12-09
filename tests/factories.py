from __future__ import annotations

from datetime import UTC, datetime, timedelta

from budline.engine import Block, StationLink
from budline.equipment import Conditions
from budline.stations import Reading
from budline.stations.series import Series

FROST_NIGHT = datetime(2025, 4, 12, 11, 0, tzinfo=UTC)


def trailing_series(
    station: str,
    temps: list[float | None],
    end: datetime = FROST_NIGHT,
    step_min: int = 10,
    upper_delta: float | None = None,
    rh: float | None = None,
    wind: float | None = None,
) -> Series:
    """Readings spaced step_min apart, the last one landing on end."""
    n = len(temps)
    out = []
    for i, t in enumerate(temps):
        out.append(
            Reading(
                station,
                end - timedelta(minutes=step_min * (n - 1 - i)),
                air_temp_c=t,
                upper_temp_c=None if upper_delta is None or t is None else t + upper_delta,
                rh_pct=rh,
                wind_speed_mps=wind,
            )
        )
    return Series(out)


def leading_series(station: str, start: datetime, step_min: int, **columns: list[float | None]) -> Series:
    """Readings from start forward, one column list per measured field."""
    lengths = {len(v) for v in columns.values()}
    if len(lengths) != 1:
        raise ValueError("columns differ in length")
    (n,) = lengths
    return Series(
        Reading(station, start + timedelta(minutes=step_min * i), **{k: v[i] for k, v in columns.items()})
        for i in range(n)
    )


def make_block(**overrides) -> Block:
    base = {
        "block_id": "b7",
        "name": "Lower Gala",
        "crop": "apple",
        "area_ha": 4.0,
        "lat": 47.4,
        "lon": -120.3,
        "stations": (StationLink("st-a"),),
    }
    base.update(overrides)
    return Block(**base)


FULL_BLOOM_T10 = -2.2
DAWN = datetime(2025, 4, 12, 13, 20, tzinfo=UTC)


def conditions(canopy: float, at: datetime = FROST_NIGHT, sunrise: datetime | None = DAWN, **kw) -> Conditions:
    return Conditions(at, canopy, kw.pop("critical", FULL_BLOOM_T10), sunrise=sunrise, **kw)


def farm_with_contacts(db, *contacts: dict, timezone: str = "UTC") -> int:
    """A bare farm row plus contacts given as ContactRow keyword dicts. Returns the farm id."""
    from budline.db.models import ContactRow, FarmRow

    with db.transaction() as s:
        farm = FarmRow(name="F", lat=47, lon=-120, timezone=timezone)
        s.add(farm)
        s.flush()
        s.add_all(ContactRow(farm_id=farm.id, **c) for c in contacts)
        return farm.id


MORNING_8 = datetime(2025, 4, 12, 8, 0, tzinfo=UTC)


def tower_reading(minutes: float, temp: float | None, station: str = "nw-tower", start: datetime = MORNING_8, **kw):
    """A reading for the fixture farm's tower station, minutes after start."""
    return Reading(station, start + timedelta(minutes=minutes), air_temp_c=temp, **kw)


def frost_signal_for(block: str, level, facts: dict | None = None, summary: str = "cold"):
    from budline.alerts import AlertKind, Signal

    return Signal(f"block:{block}", AlertKind.FROST, level, summary, block, facts=facts or {})


def open_alerts_for(db, farm_id: int, at: datetime, *signals) -> list[int]:
    """Reconcile the given signals once and hand back the ids of the alerts they opened, in order."""
    from budline.alerts import reconcile

    with db.transaction() as s:
        return [o.alert.id for o in reconcile(s, farm_id, list(signals), at)]


def add_assessments(db, block_code: str, rows, t10_c: float = -2.2) -> None:
    """rows: (evaluated_at, level, canopy_temp_c, payload) tuples for one block of the fixture farm."""
    from sqlalchemy import select

    from budline.db.models import AssessmentRow, BlockRow

    with db.transaction() as s:
        pk = s.scalar(select(BlockRow.id).where(BlockRow.code == block_code))
        s.add_all(
            AssessmentRow(block_id=pk, evaluated_at=at, level=int(level), canopy_temp_c=canopy, t10_c=t10_c,
                          projected_min_c=(payload or {}).pop("projected_min_c", None), payload=payload or {})
            for at, level, canopy, payload in rows
        )


def store_readings(db, farm_id: int, rows, station: str = "nw-tower", now: datetime | None = None):
    """Push readings for one fixture station through the normal ingest path."""
    from budline.db import readings as repo
    from budline.ingest import ingest_readings

    rows = list(rows)
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, station)
        return ingest_readings(s, st, rows, now or max(r.observed_at for r in rows) + timedelta(hours=1))


def scout_stage(db, block_code: str, stage: str, at: datetime, progress: float = 0.0) -> None:
    from sqlalchemy import select

    from budline.db.models import BlockRow, StageObservationRow

    with db.transaction() as s:
        pk = s.scalar(select(BlockRow.id).where(BlockRow.code == block_code))
        s.add(StageObservationRow(block_id=pk, stage=stage, progress=progress, observed_at=at, source="scout"))
