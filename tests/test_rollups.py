from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from budline.db import readings as repo
from budline.db.models import BlockRow, StageObservationRow, StationDayRow
from budline.evaluation import current_stage
from budline.ingest import ingest_readings
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import ROLLUP_DAYS, build_registry
from budline.phenology import DEFAULT_TABLES
from budline.phenology.chill import ChillTally, chill_hours, season_utah, utah_units
from budline.phenology.degree_days import DailyExtremes, fahrenheit_milestones
from budline.phenology.estimate import APPLE_RED_DELICIOUS_F, anchor_gdd, anchored_estimate, apple_model, model_for
from budline.rollups import daily_extremes, local_day_bounds, rollup_station, summarise_day
from budline.stations import Reading
from budline.stations.series import Series

PACIFIC = ZoneInfo("America/Los_Angeles")


@pytest.mark.parametrize(
    ("temps", "units"),
    [([0.0, 1.0], 0.0), ([2.0, 5.0, 9.0], 2.5), ([10.0, 13.0], 0.5), ([17.0, 20.0], -1.5)],
)
def test_utah_units(temps, units):
    assert utah_units(temps) == units


def test_chill_hours_and_tally():
    assert chill_hours([-1.0, 0.0, 3.5, 7.2, 7.3]) == 3
    assert ChillTally(3, 2.5) + ChillTally(1, -1.0) == ChillTally(4, 1.5)


def test_season_utah_never_negative():
    assert season_utah([-5, 3, -1, 4]) == 6


def test_local_day_bounds_across_dst():
    start, end = local_day_bounds(date(2025, 3, 9), PACIFIC)
    assert end - start == timedelta(hours=23)
    assert start == datetime(2025, 3, 9, 8, tzinfo=UTC)


def _day_series(day, tz, temps, step_min=60, station="s"):
    start, _ = local_day_bounds(day, tz)
    return Series(Reading(station, start + timedelta(minutes=step_min * i), air_temp_c=t) for i, t in enumerate(temps))


def test_summarise_day():
    temps = [2.0] * 6 + [8.0] * 6 + [14.0] * 6 + [5.0] * 6
    s = summarise_day(_day_series(date(2025, 4, 10), PACIFIC, temps), date(2025, 4, 10), PACIFIC)
    assert (s.tmin_c, s.tmax_c) == (2.0, 14.0)
    assert s.samples == 24
    assert s.coverage == pytest.approx(1.0)
    assert s.chill_hours == 12
    assert s.utah_units == pytest.approx(6 * 0.5 + 6 * 1.0 + 6 * 0.0 + 6 * 1.0)


def test_summarise_partial_and_empty_day():
    s = summarise_day(_day_series(date(2025, 4, 10), PACIFIC, [3.0] * 6), date(2025, 4, 10), PACIFIC, expected=24)
    assert s.coverage == pytest.approx(0.25)
    empty = summarise_day(Series(), date(2025, 4, 10), PACIFIC)
    assert (empty.samples, empty.tmin_c) == (0, None)


def test_rollup_station_upserts(farm_db):
    db, farm_id = farm_db
    day = date(2025, 4, 10)
    start, _ = local_day_bounds(day, PACIFIC)
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        rs = [Reading("nw-tower", start + timedelta(hours=h), air_temp_c=float(h % 12)) for h in range(24)]
        ingest_readings(s, st, rs, start + timedelta(days=2))
        rows = rollup_station(s, st, PACIFIC, day, day + timedelta(days=1))
        assert [r.samples for r in rows] == [24, 0]
        again = rollup_station(s, st, PACIFIC, day, day)
        assert again[0].id == rows[0].id
        assert len(s.scalars(select(StationDayRow)).all()) == 2
        got = daily_extremes(s, st.id, day, day + timedelta(days=1))
        assert got == [DailyExtremes(day, 0.0, 11.0)]
        with pytest.raises(ValueError):
            rollup_station(s, st, PACIFIC, day, day - timedelta(days=1))


def test_rollup_job(farm_db):
    db, farm_id = farm_db
    now = datetime(2025, 4, 13, 16, tzinfo=UTC)
    with db.transaction() as s:
        enqueue(s, ROLLUP_DAYS, {"farm_id": farm_id, "days": 2}, now=now)
    Worker(db, build_registry(), clock=lambda: now).drain()
    with db.transaction() as s:
        days = sorted({r.day for r in s.scalars(select(StationDayRow))})
        assert days == [date(2025, 4, 11), date(2025, 4, 12)]


def test_anchor_gdd_and_anchored_estimate():
    ms = fahrenheit_milestones(APPLE_RED_DELICIOUS_F)
    assert anchor_gdd(ms, "green_tip", 0.5) == pytest.approx((ms[1].gdd + ms[2].gdd) / 2)
    assert anchor_gdd(ms, "post_bloom", 1.0) == ms[-1].gdd
    assert anchor_gdd(ms, "nope", 0) is None
    pm = apple_model(2025)
    warm = [DailyExtremes(date(2025, 4, d), 6.0, 20.0) for d in range(1, 8)]
    est = anchored_estimate(pm, "tight_cluster", 0.0, warm)
    assert DEFAULT_TABLES.lookup("apple").position(est.stage) > DEFAULT_TABLES.lookup("apple").position("tight_cluster")
    assert anchored_estimate(pm, "nope", 0, warm) is None


@pytest.mark.parametrize(("crop", "key"), [("Apple", "apple"), ("pear", "pear"), ("Cherry", "sweet_cherry"),
                                           ("nectarine", "peach")])
def test_model_registry(crop, key):
    assert model_for(crop, 2025).crop == key
    assert model_for("kiwi", 2025) is None


def test_every_model_stage_exists_in_its_table():
    from budline.phenology import DEFAULT_TABLES
    from budline.phenology.estimate import SPECS

    for crop, spec in SPECS.items():
        table = DEFAULT_TABLES.lookup(crop)
        for stage, _ in spec.milestones_f:
            table.stage(stage)
        gdds = [g for _, g in spec.milestones_f]
        assert gdds == sorted(gdds), crop


def test_chill_biofix():
    from budline.phenology.estimate import chill_biofix

    days = [(date(2024, 11, 1) + timedelta(days=i), 10.0) for i in range(120)]
    assert chill_biofix(days, 1000) == date(2025, 2, 9)
    assert chill_biofix(days, 5000) is None
    assert chill_biofix(days, 0) is None


def _warm_days(db, farm_id, first, n, tmin=6.0, tmax=22.0):
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        for i in range(n):
            s.add(StationDayRow(station_id=st.id, day=first + timedelta(days=i), tmin_c=tmin, tmax_c=tmax,
                                samples=288, coverage=1.0))
        return st.id


def _b7(s):
    return s.scalar(select(BlockRow).where(BlockRow.code == "b7"))


def test_current_stage_moves_scouted_stage_forward(farm_db, hillside_farm):
    db, farm_id = farm_db
    station_pk = _warm_days(db, farm_id, date(2025, 4, 1), 12)
    with db.transaction() as s:
        b7 = _b7(s)
        s.add(StageObservationRow(block_id=b7.id, stage="tight_cluster", progress=0.0,
                                  observed_at=datetime(2025, 3, 31, 18, tzinfo=UTC)))
    now = datetime(2025, 4, 13, 10, tzinfo=UTC)
    with db.transaction() as s:
        st = current_stage(s, _b7(s).id, hillside_farm.blocks["b7"], DEFAULT_TABLES, now, PACIFIC, station_pk)
        assert st.source == "scout+model"
        table = DEFAULT_TABLES.lookup("apple")
        assert table.position(st.stage) > table.position("tight_cluster")


def test_current_stage_without_scouting_uses_model(farm_db, hillside_farm):
    db, farm_id = farm_db
    station_pk = _warm_days(db, farm_id, date(2025, 1, 1), 102, tmin=-2.0, tmax=9.0)
    now = datetime(2025, 4, 13, 10, tzinfo=UTC)
    with db.transaction() as s:
        st = current_stage(s, _b7(s).id, hillside_farm.blocks["b7"], DEFAULT_TABLES, now, PACIFIC, station_pk)
        assert st.source == "model"


def test_current_stage_falls_back_when_days_missing(farm_db, hillside_farm):
    db, farm_id = farm_db
    station_pk = _warm_days(db, farm_id, date(2025, 4, 1), 3)
    with db.transaction() as s:
        b7 = _b7(s)
        s.add(StageObservationRow(block_id=b7.id, stage="first_pink", progress=0.2,
                                  observed_at=datetime(2025, 3, 31, 18, tzinfo=UTC)))
    now = datetime(2025, 4, 13, 10, tzinfo=UTC)
    with db.transaction() as s:
        st = current_stage(s, _b7(s).id, hillside_farm.blocks["b7"], DEFAULT_TABLES, now, PACIFIC, station_pk)
        assert (st.stage, st.source) == ("first_pink", "scout")
        plain = current_stage(s, _b7(s).id, hillside_farm.blocks["b7"], DEFAULT_TABLES)
        assert plain.stage == "first_pink"


def test_cherry_block_uses_its_own_model(farm_db, hillside_farm):
    db, farm_id = farm_db
    station_pk = _warm_days(db, farm_id, date(2025, 1, 1), 102)
    now = datetime(2025, 4, 13, 10, tzinfo=UTC)
    with db.transaction() as s:
        c2 = s.scalar(select(BlockRow).where(BlockRow.code == "c2"))
        st = current_stage(s, c2.id, hillside_farm.blocks["c2"], DEFAULT_TABLES, now, PACIFIC, station_pk)
        assert st.source == "model"
        DEFAULT_TABLES.lookup("sweet_cherry").stage(st.stage)
