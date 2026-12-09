from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from budline import damage
from budline.db.models import AssessmentRow, BlockRow
from budline.phenology import critical_table
from budline.solar import frost_night
from tests.api_support import NOW

NIGHT = date(2025, 4, 12)
AT = datetime(2025, 4, 13, 18, 0, tzinfo=UTC)


def b7(s):
    return s.scalar(select(BlockRow).where(BlockRow.code == "b7"))


def cold_night(db, low=-3.0, day=NIGHT):
    with db.transaction() as s:
        blk = b7(s)
        n = frost_night(day, blk.lat, blk.lon)
        for i, t in enumerate([0.0, -1.5, low, -2.0]):
            s.add(AssessmentRow(block_id=blk.id, evaluated_at=n.sunset + timedelta(hours=2 + i), level=3,
                                canopy_temp_c=t, t10_c=-2.2, projected_min_c=None, payload={}))


def test_record_sample_validation(farm_db):
    db, _ = farm_db
    with db.transaction() as s:
        blk = b7(s)
        with pytest.raises(ValueError):
            damage.record_sample(s, blk, NIGHT, "full_bloom", 50, 60, AT, "ana")
        with pytest.raises(ValueError):
            damage.record_sample(s, blk, NIGHT, "full_bloom", 0, 0, AT, "ana")
        with pytest.raises(ValueError, match="not a apple stage"):
            damage.record_sample(s, blk, NIGHT, "popcorn", 50, 5, AT, "ana")
        with pytest.raises(ValueError):
            damage.record_sample(s, blk, NIGHT, "full_bloom", 50, 5, datetime(2025, 4, 11, tzinfo=UTC), "ana")


def test_night_minimum_and_compare(farm_db):
    db, _ = farm_db
    cold_night(db)
    with db.transaction() as s:
        blk = b7(s)
        assert damage.night_minimum(s, blk, NIGHT) == -3.0
        assert damage.night_minimum(s, blk, NIGHT - timedelta(days=3)) is None
        damage.record_sample(s, blk, NIGHT, "full_bloom", 60, 30, AT, "ana")
        damage.record_sample(s, blk, NIGHT, "full_bloom", 40, 30, AT, "ben")
        (c,) = damage.compare(s, blk)
    expected = critical_table("apple").stage("full_bloom").kill_fraction(-3.0)
    assert c.buds_cut == 100
    assert c.observed_kill == pytest.approx(0.6)
    assert c.expected_kill == pytest.approx(expected)
    assert c.surprise == pytest.approx(0.6 - expected)


def test_hardiness_shift_directions():
    table = critical_table("apple")
    st = table.stage("full_bloom")
    low = st.t50_c
    tender = damage.Comparison(NIGHT, "full_bloom", low, 0.5, 0.9, 200)
    hardy = damage.Comparison(NIGHT, "full_bloom", low, 0.5, 0.1, 200)
    assert damage.hardiness_shift("b7", [tender], table).shift_c > 0
    assert damage.hardiness_shift("b7", [hardy], table).shift_c < 0
    assert "tender" in damage.hardiness_shift("b7", [tender], table).describe
    assert "hardy" in damage.hardiness_shift("b7", [hardy], table).describe
    even = damage.Comparison(NIGHT, "full_bloom", low, 0.5, 0.5, 200)
    assert "like the published tables" in damage.hardiness_shift("b7", [even], table).describe
    assert damage.hardiness_shift("b7", [damage.Comparison(NIGHT, "full_bloom", None, None, 0.5, 200)], table) is None
    assert damage.hardiness_shift("b7", [damage.Comparison(NIGHT, "full_bloom", low, 0.5, 0.5, 10)], table) is None


def test_damage_api(env, api, farm_db):
    db, farm_id = farm_db
    cold_night(db)
    url = f"/farms/{farm_id}/blocks/b7/damage"
    body = {"night_of": NIGHT.isoformat(), "stage": "full_bloom", "buds_cut": 100, "buds_dead": 80}
    assert api.post(url, "operator", json=body).status_code == 201
    assert api.post(url, "operator", json={**body, "buds_dead": 101}).status_code == 422
    assert api.post(url, "operator", json={**body, "stage": "popcorn"}).status_code == 422
    assert api.post(url, "viewer", json=body).status_code == 404
    report = api.get(url, "owner").json()
    assert report["nights"][0]["observed_kill"] == 0.8
    assert report["shift_c"] > 0
    assert "tender" in report["verdict"]
    _ = NOW


def test_damage_csv_and_report_endpoints(env, api, farm_db, cli):
    import csv
    import io

    db, farm_id = farm_db
    cold_night(db)
    body = {"night_of": NIGHT.isoformat(), "stage": "full_bloom", "buds_cut": 50, "buds_dead": 20}
    api.post(f"/farms/{farm_id}/blocks/b7/damage", "operator", json=body)
    text = api.get(f"/farms/{farm_id}/reports/damage", "owner").text
    rows = list(csv.DictReader(io.StringIO(text)))
    assert rows == [{"block": "b7", "night_of": "2025-04-12", "stage": "full_bloom", "min_canopy_c": "-3.0",
                     "expected_kill": rows[0]["expected_kill"], "observed_kill": "0.40", "buds_cut": "50"}]
    assert api.get(f"/farms/{farm_id}/reports/damage", "viewer").text.count("\n") == 1
    assert cli("report", "damage", "1").output.startswith("block,night_of")


def test_to_csv_generic():
    from budline.reports import to_csv

    assert to_csv([1, 2], [("n", lambda x: x), ("sq", lambda x: x * x)]) == "n,sq\n1,1\n2,4\n"
