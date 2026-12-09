import csv
import io
import json
import zipfile
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from budline import damage
from budline import operations as ops
from budline.db import readings as repo
from budline.db.models import BlockRow
from budline.ingest import ingest_readings
from budline.reports import Prices, build_claim, claim_filename, claim_summary, claim_zip, iso, rounded
from budline.reports.claim import coldest_nights, night_of, station_records
from budline.stations import Reading
from tests.factories import add_assessments

PACIFIC = ZoneInfo("America/Los_Angeles")
EVENING = datetime(2025, 4, 13, 4, 0, tzinfo=UTC)
START = datetime(2025, 4, 10, 7, 0, tzinfo=UTC)
END = datetime(2025, 4, 16, 7, 0, tzinfo=UTC)
NOW = datetime(2025, 4, 16, 18, 0, tzinfo=UTC)


def frosty(db, farm_id):
    add_assessments(db, "b7", [
        (EVENING + timedelta(minutes=10 * i), lvl, temp, {"minutes_below_t10": 15 * (lvl == 4),
                                                         "decisions": {"wm-3": {"verdict": "start"}}})
        for i, (lvl, temp) in enumerate([(2, -0.8), (3, -1.9), (4, -2.7), (3, -2.0)])
    ])
    add_assessments(db, "c2", [(EVENING + timedelta(minutes=10 * i), 1, 1.5 - 0.1 * i, {}) for i in range(4)])
    with db.transaction() as s:
        ops.start_run(s, ops.EquipmentRef(farm_id, "b7", "wm-3"), EVENING, "ana")
        ops.stop_run(s, ops.EquipmentRef(farm_id, "b7", "wm-3"), EVENING + timedelta(hours=5), "ana")
        b7 = s.scalar(select(BlockRow).where(BlockRow.code == "b7"))
        damage.record_sample(s, b7, date(2025, 4, 12), "full_bloom", 100, 35, NOW, "ana")
        damage.record_sample(s, b7, date(2025, 3, 1), "silver_tip", 80, 0, NOW, "ana")
        st = repo.station_by_code(s, farm_id, "nw-tower")
        ingest_readings(s, st, [Reading("nw-tower", EVENING, air_temp_c=-0.4, battery_v=11.0),
                                Reading("nw-tower", EVENING + timedelta(minutes=5), air_temp_c=99.0)], NOW)


@pytest.mark.parametrize(
    ("utc", "evening"),
    [(datetime(2025, 4, 13, 4, 0, tzinfo=UTC), date(2025, 4, 12)),
     (datetime(2025, 4, 13, 22, 0, tzinfo=UTC), date(2025, 4, 13)),
     (datetime(2025, 4, 13, 18, 59, tzinfo=UTC), date(2025, 4, 12))],
)
def test_night_of(utc, evening):
    assert night_of(utc, PACIFIC) == evening


def test_coldest_nights_and_station_records(farm_db):
    db, farm_id = farm_db
    frosty(db, farm_id)
    with db.transaction() as s:
        nights = coldest_nights(s, farm_id, START, END, PACIFIC)
        stations = {r.station: r for r in station_records(s, farm_id, START, END)}
    assert [(n.block, n.night_of, n.min_canopy_c) for n in nights] == [
        ("b7", date(2025, 4, 12), -2.7), ("c2", date(2025, 4, 12), pytest.approx(1.2))]
    assert nights[0].margin_c == pytest.approx(-0.5)
    assert (stations["nw-tower"].warnings, stations["nw-tower"].rejects) == (1, 1)
    assert stations["hilltop"].last_seen_at is None


def test_build_claim_filters_window_and_blocks(farm_db):
    db, farm_id = farm_db
    frosty(db, farm_id)
    with db.transaction() as s:
        full = build_claim(s, farm_id, START, END, NOW)
        only_c2 = build_claim(s, farm_id, START, END, NOW, visible=lambda b: b == "c2")
    assert full.blocks == ["b7", "c2"]
    assert [e.block for e in full.events] == ["b7"]
    assert [c.night_of for _, c in full.damage] == [date(2025, 4, 12)]
    assert [u.equipment for u in full.usage] == ["wm-3"]
    assert only_c2.events == [] and only_c2.damage == [] and only_c2.usage == []
    assert only_c2.blocks == ["c2"]
    assert len(only_c2.stations) == 2


def test_claim_summary(farm_db):
    db, farm_id = farm_db
    frosty(db, farm_id)
    with db.transaction() as s:
        pkg = build_claim(s, farm_id, START, END, NOW)
    summary = claim_summary(pkg, Prices(kwh=0.1))
    b7 = summary["blocks"]["b7"]
    assert b7 == {"events": 1, "worst_margin_c": -0.5, "equipment_hours": 5.0, "buds_cut": 100, "buds_dead": 35,
                  "observed_kill": 0.35}
    assert summary["blocks"]["c2"]["observed_kill"] is None
    assert summary["equipment_cost"] == pytest.approx(5 * 82 * 0.1)
    assert summary["events"][0]["peak"] == "damage_likely"
    assert summary["farm"] == "Hillside Orchards"
    json.dumps(summary)


def test_claim_zip_contents(farm_db):
    db, farm_id = farm_db
    frosty(db, farm_id)
    with db.transaction() as s:
        pkg = build_claim(s, farm_id, START, END, NOW)
    zf = zipfile.ZipFile(io.BytesIO(claim_zip(pkg)))
    assert sorted(zf.namelist()) == ["bud_cuttings.csv", "coldest_nights.csv", "equipment.csv", "frost_events.csv",
                                     "stations.csv", "summary.json"]
    nights = list(csv.DictReader(io.StringIO(zf.read("coldest_nights.csv").decode())))
    assert nights[0]["coldest_at"] == "2025-04-12T21:20-07:00"
    assert json.loads(zf.read("summary.json"))["blocks"]["b7"]["events"] == 1
    stations = list(csv.DictReader(io.StringIO(zf.read("stations.csv").decode())))
    assert {r["station"]: r["qc_rejects"] for r in stations} == {"hilltop": "0", "nw-tower": "1"}
    assert claim_filename(pkg) == "hillside-orchards-claim-2025-04-10-2025-04-16.zip"


def test_empty_claim(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        pkg = build_claim(s, farm_id, START, END, NOW)
    assert pkg.blocks == []
    assert claim_summary(pkg)["equipment_cost"] == 0
    assert "summary.json" in zipfile.ZipFile(io.BytesIO(claim_zip(pkg))).namelist()


def test_export_helpers():
    assert rounded(None) == ""
    assert rounded(1.234, 1) == "1.2"
    assert iso(None) == ""
    assert iso(date(2025, 4, 12)) == "2025-04-12"
    assert iso(EVENING, PACIFIC) == "2025-04-12T21:00-07:00"


def test_claim_endpoint(env, api, farm_db):
    db, farm_id = farm_db
    frosty(db, farm_id)
    params = {"from": START.isoformat(), "to": END.isoformat()}
    r = api.get(f"/farms/{farm_id}/reports/claim", "manager", params=params)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert "hillside-orchards-claim" in r.headers["content-disposition"]
    summary = json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("summary.json"))
    assert set(summary["blocks"]) == {"b7", "c2"}
    assert api.get(f"/farms/{farm_id}/reports/claim", "operator", params=params).status_code == 403
    assert api.get(f"/farms/{farm_id}/reports/claim", "manager", params={"from": "2024-01-01T00:00:00Z"}
                   ).status_code == 422


def test_claim_cli(cli, tmp_path):
    out = tmp_path / "claim.zip"
    text = cli("report", "claim", "1", "--from", "2025-04-10", "--to", "2025-04-15", "--out", str(out)).output
    assert "0 frost events over 0 blocks" in text
    assert zipfile.is_zipfile(out)
    assert cli("report", "claim", "1", "--from", "2025-04-15", "--to", "2025-04-10", ok=False).exit_code != 0
    assert cli("report", "claim", "1", "--from", "April", ok=False).exit_code != 0
