from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, StatementError

from budline.db.models import EquipmentRow, EquipmentRunRow, FarmRow, ReadingRow, StationRow


def _farm(session):
    farm = FarmRow(name="F", lat=47.0, lon=-120.0)
    session.add(farm)
    session.flush()
    st = StationRow(farm_id=farm.id, code="s1")
    session.add(st)
    session.flush()
    return farm, st


def test_utc_roundtrip(db):
    local = datetime(2025, 4, 12, 3, 0, tzinfo=timezone(timedelta(hours=-7)))
    with db.transaction() as s:
        _, st = _farm(s)
        s.add(ReadingRow(station_id=st.id, observed_at=local, air_temp_c=1.0))
    with db.transaction() as s:
        row = s.scalar(select(ReadingRow))
        assert row.observed_at == datetime(2025, 4, 12, 10, 0, tzinfo=UTC)
        assert row.observed_at.tzinfo is UTC


def test_naive_datetime_refused(db):
    with pytest.raises(StatementError):
        with db.transaction() as s:
            _, st = _farm(s)
            s.add(ReadingRow(station_id=st.id, observed_at=datetime(2025, 4, 12)))
            s.flush()


def test_reading_unique_per_station_time(db):
    at = datetime(2025, 4, 12, 10, tzinfo=UTC)
    with pytest.raises(IntegrityError):
        with db.transaction() as s:
            _, st = _farm(s)
            s.add_all([ReadingRow(station_id=st.id, observed_at=at), ReadingRow(station_id=st.id, observed_at=at)])
            s.flush()


def test_foreign_keys_enforced(db):
    with pytest.raises(IntegrityError):
        with db.transaction() as s:
            s.add(ReadingRow(station_id=999, observed_at=datetime(2025, 4, 12, tzinfo=UTC)))
            s.flush()


def test_cascade_delete_farm(db):
    with db.transaction() as s:
        farm, st = _farm(s)
        s.add(ReadingRow(station_id=st.id, observed_at=datetime(2025, 4, 12, tzinfo=UTC)))
    with db.transaction() as s:
        s.delete(s.scalar(select(FarmRow)))
    with db.transaction() as s:
        assert s.scalar(select(ReadingRow)) is None
        assert s.scalar(select(StationRow)) is None


def test_transaction_rolls_back_on_error(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as s:
            _farm(s)
            raise RuntimeError("boom")
    with db.transaction() as s:
        assert s.scalar(select(FarmRow)) is None


def test_run_open_property(db, hillside_farm):
    from budline.db import sync_farm

    with db.transaction() as s:
        sync_farm(s, hillside_farm)
        eq = s.scalar(select(EquipmentRow).where(EquipmentRow.code == "wm-3"))
        run = EquipmentRunRow(equipment=eq, started_at=datetime(2025, 4, 12, 9, tzinfo=UTC))
        s.add(run)
        s.flush()
        assert run.open
        run.stopped_at = datetime(2025, 4, 12, 14, tzinfo=UTC)
        assert not run.open
