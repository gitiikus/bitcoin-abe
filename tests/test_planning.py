import math
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from budline import inventory
from budline.db import readings as repo
from budline.db.models import BlockRow, StageObservationRow
from budline.equipment import SprinklerZone, WindMachine
from budline.equipment.base import PowerSource
from budline.equipment.heater import HeaterKind, HeaterSet
from budline.equipment.rates import Rates, rates_of
from budline.ingest import ingest_readings
from budline.planning import crossing_time, plan_night, tonight
from budline.solar import Night, frost_night
from budline.stations import Reading

PACIFIC = ZoneInfo("America/Los_Angeles")
LAT, LON = 47.42, -120.31


@pytest.mark.parametrize(
    ("item", "rates"),
    [
        (WindMachine("w", fuel_l_per_h=30), Rates(fuel_per_h=30, fuel_unit="L")),
        (WindMachine("e", power=PowerSource.ELECTRIC, electric_kw=82), Rates(kwh_per_h=82)),
        (SprinklerZone("z", 2, 3), Rates(water_m3_per_h=60)),
        (HeaterSet("h", HeaterKind.PROPANE, 10, 1), Rates(fuel_per_h=22, fuel_unit="kg")),
    ],
)
def test_rates_of(item, rates):
    assert rates_of(item) == rates


def test_rates_draw_and_type_error():
    assert Rates(fuel_per_h=3, water_m3_per_h=9).draw("water") == 9
    assert Rates(fuel_per_h=3, water_m3_per_h=9).draw("diesel") == 3
    with pytest.raises(TypeError):
        rates_of("pump")


def test_crossing_time():
    n = Night(date(2025, 4, 12), datetime(2025, 4, 13, 3, tzinfo=UTC), datetime(2025, 4, 13, 13, tzinfo=UTC))
    assert crossing_time(n, 8.0, 2.0, 0.0) is None
    assert crossing_time(n, -1.0, -3.0, 0.0) == n.sunset
    mid = crossing_time(n, 8.0, -2.0, 3.0)
    assert mid == n.sunset + timedelta(hours=10 * 0.25)


def test_tonight_switches_at_sunrise():
    morning = frost_night(date(2025, 4, 12), LAT, LON).sunrise
    assert tonight(morning - timedelta(minutes=5), LAT, LON, PACIFIC).evening == date(2025, 4, 12)
    assert tonight(morning + timedelta(hours=2), LAT, LON, PACIFIC).evening == date(2025, 4, 13)


def _cold_evening(db, farm_id, evening=date(2025, 4, 12)):
    n = frost_night(evening, LAT, LON)
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        rows = [Reading("nw-tower", n.sunset + timedelta(minutes=15 * k), air_temp_c=6.0 - 2.6 * math.sqrt(k / 4),
                        dew_point_c=-6.0, upper_temp_c=7.0) for k in range(13)]
        ingest_readings(s, st, rows, n.sunset + timedelta(hours=4))
        b7 = s.scalar(select(BlockRow).where(BlockRow.code == "b7"))
        s.add(StageObservationRow(block_id=b7.id, stage="full_bloom", progress=0.0, source="scout",
                                  observed_at=n.sunset - timedelta(days=1)))
        inventory.log_event(s, inventory.supply(s, farm_id, "shop-diesel"), inventory.EventKind.COUNT, 100,
                            n.sunset - timedelta(hours=2), "ana")
    return n


def test_plan_flags_cold_block(farm_db):
    db, farm_id = farm_db
    n = _cold_evening(db, farm_id)
    now = n.sunset + timedelta(hours=3, minutes=5)
    with db.transaction() as s:
        plan = plan_night(s, farm_id, now)
    blocks = {b.block: b for b in plan.blocks}
    assert blocks["b7"].at_risk
    assert blocks["b7"].stage == "full_bloom"
    assert blocks["b7"].equipment == ["wm-3", "z7a"]
    assert blocks["b7"].hours > 0
    assert n.sunset <= blocks["b7"].start_by <= n.sunrise
    assert not plan.quiet


def test_plan_quiet_without_data(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        plan = plan_night(s, farm_id, datetime(2025, 4, 13, 2, tzinfo=UTC))
    assert plan.quiet
    assert any("no projection" in n for n in plan.notes)
    assert plan.supplies == []


def test_plan_endpoint_and_cli(env, api, farm_db, cli):
    db, farm_id = farm_db
    body = api.get(f"/farms/{farm_id}/plan", "viewer").json()
    assert body["quiet"] is True
    assert {b["block"] for b in body["blocks"]} == {"c2"}
    assert "night of" in cli("plan", "1").output
