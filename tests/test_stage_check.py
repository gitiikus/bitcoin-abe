from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from budline.db import readings as repo
from budline.db.models import BlockRow, StageObservationRow, StationDayRow
from budline.stage_check import ModelCheck, StageMiss, check_block


def seed_days(db, farm_id, n=100, tmin=1.0, tmax=14.0):
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        for i in range(n):
            s.add(StationDayRow(station_id=st.id, day=date(2025, 1, 1) + timedelta(days=i), tmin_c=tmin, tmax_c=tmax,
                                samples=288, coverage=1.0))


def scout(db, stage, when):
    with db.transaction() as s:
        b7 = s.scalar(select(BlockRow).where(BlockRow.code == "b7"))
        s.add(StageObservationRow(block_id=b7.id, stage=stage, progress=0.0, observed_at=when, source="scout"))


def test_check_block_compares_each_scouting(farm_db):
    db, farm_id = farm_db
    seed_days(db, farm_id)
    scout(db, "silver_tip", datetime(2025, 3, 1, 18, tzinfo=UTC))
    scout(db, "tight_cluster", datetime(2025, 4, 5, 18, tzinfo=UTC))
    with db.transaction() as s:
        result = check_block(s, s.scalar(select(BlockRow).where(BlockRow.code == "b7")))
    assert result.station == "nw-tower"
    assert [m.scouted for m in result.misses] == ["silver_tip", "tight_cluster"]
    assert all(m.modelled is not None for m in result.misses)
    assert result.mean_off is not None


def test_check_block_without_history(farm_db):
    db, _ = farm_db
    scout(db, "green_tip", datetime(2025, 3, 20, 18, tzinfo=UTC))
    with db.transaction() as s:
        result = check_block(s, s.scalar(select(BlockRow).where(BlockRow.code == "b7")))
    assert result.misses[0].modelled is None
    assert result.verdict == "nothing to compare yet"


@pytest.mark.parametrize(("offs", "fragment"), [((0, 0), "keeps up"), ((2, 1), "ahead of"), ((-1, -2), "behind")])
def test_verdicts(offs, fragment):
    misses = tuple(StageMiss(date(2025, 4, 1), "a", "b", o) for o in offs)
    assert fragment in ModelCheck("b7", "s", misses).verdict


def test_phenology_endpoint(env, api, farm_db):
    db, farm_id = farm_db
    seed_days(db, farm_id)
    scout(db, "half_inch_green", datetime(2025, 3, 25, 18, tzinfo=UTC))
    body = api.get(f"/farms/{farm_id}/blocks/b7/phenology", "operator").json()
    assert body["station"] == "nw-tower"
    assert body["observations"][0]["scouted"] == "half_inch_green"
    assert api.get(f"/farms/{farm_id}/blocks/c2/phenology", "operator").status_code == 404


def test_cli_phenology(cli):
    out = cli("phenology", "1", "b7").output
    assert out.strip().endswith("nothing to compare yet")
    assert cli("phenology", "1", "zz", ok=False).exit_code != 0
