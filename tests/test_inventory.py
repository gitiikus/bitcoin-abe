from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from budline import inventory
from budline import operations as ops
from budline.alerts import open_alerts
from budline.alerts.messages import summary
from budline.db.models import EquipmentRow, SupplyRow
from budline.engine import RiskLevel
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import SUPPLY_CHECK, build_registry
from tests.api_support import auth

T0 = datetime(2025, 4, 13, 2, 0, tzinfo=UTC)


def diesel(s, farm_id):
    return inventory.supply(s, farm_id, "shop-diesel")


def test_supply_synced_from_farm_file(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        row = diesel(s, farm_id)
        assert (row.kind, row.unit, row.capacity, row.low_mark) == ("diesel", "L", 4000, 800)
        heaters = s.scalar(select(EquipmentRow).where(EquipmentRow.code == "c2-stacks"))
        assert heaters.supply == "shop-diesel"
        with pytest.raises(LookupError):
            inventory.supply(s, farm_id, "nope")


def test_level_counts_deliveries_draws_and_equipment(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        row = diesel(s, farm_id)
        inventory.log_event(s, row, inventory.EventKind.COUNT, 3000, T0, "ana")
        inventory.log_event(s, row, inventory.EventKind.DELIVERY, 500, T0 + timedelta(hours=1), "ana")
        inventory.log_event(s, row, inventory.EventKind.DRAW, 100, T0 + timedelta(hours=1), "ana", "tractor")
        ops.start_run(s, ops.EquipmentRef(farm_id, "c2", "c2-stacks"), T0 + timedelta(hours=2), "ana")
        ops.stop_run(s, ops.EquipmentRef(farm_id, "c2", "c2-stacks"), T0 + timedelta(hours=4), "ana")
        lv = inventory.level(s, row, T0 + timedelta(hours=5))
    assert lv.on_hand == pytest.approx(3000 + 500 - 100 - 2 * 90 * 2.6)
    assert lv.counted_at == T0
    assert not lv.low
    assert lv.pct == pytest.approx(100 * lv.on_hand / 4000)


def test_level_without_count_starts_full_and_never_goes_negative(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        row = diesel(s, farm_id)
        assert inventory.level(s, row, T0).on_hand == 4000
        inventory.log_event(s, row, inventory.EventKind.DRAW, 9000, T0, "ana")
        assert inventory.level(s, row, T0 + timedelta(minutes=1)).on_hand == 0


@pytest.mark.parametrize(("amount", "kind"), [(-1, inventory.EventKind.DRAW), (5000, inventory.EventKind.COUNT)])
def test_bad_events(farm_db, amount, kind):
    db, farm_id = farm_db
    with db.transaction() as s:
        with pytest.raises(ValueError):
            inventory.log_event(s, diesel(s, farm_id), kind, amount, T0, "ana")


@pytest.mark.parametrize(("count", "level"), [(700, RiskLevel.WARNING), (300, RiskLevel.CRITICAL)])
def test_supply_signals(farm_db, count, level):
    db, farm_id = farm_db
    with db.transaction() as s:
        inventory.log_event(s, diesel(s, farm_id), inventory.EventKind.COUNT, count, T0, "ana")
        (sig,) = inventory.supply_signals(s, farm_id, T0)
    assert sig.level is level
    assert sig.subject == "supply:shop-diesel"
    assert summary("supply", sig.facts, lang="es").startswith("shop-diesel bajó a")


def test_supply_check_job(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        inventory.log_event(s, diesel(s, farm_id), inventory.EventKind.COUNT, 300, T0, "ana")
        enqueue(s, SUPPLY_CHECK, {"farm_id": farm_id}, now=T0)
    Worker(db, build_registry(), clock=lambda: T0).drain()
    with db.transaction() as s:
        assert "supply:shop-diesel" in open_alerts(s, farm_id)


def test_supply_api(env):
    client, farm_id, p = env
    base = f"/farms/{farm_id}/supplies"
    r = client.post(f"{base}/shop-diesel/events", json={"kind": "count", "amount": 1200}, headers=auth(p["operator"]))
    assert r.status_code == 201
    assert r.json() == {"code": "shop-diesel", "on_hand": 1200.0, "low": False}
    levels = client.get(base, headers=auth(p["viewer"])).json()
    assert levels[0]["pct"] == 30.0
    assert client.post(f"{base}/shop-diesel/events", json={"kind": "count", "amount": 1e6},
                       headers=auth(p["operator"])).status_code == 422
    assert client.post(f"{base}/nope/events", json={"kind": "draw", "amount": 1},
                       headers=auth(p["operator"])).status_code == 404
    assert client.post(f"{base}/shop-diesel/events", json={"kind": "draw", "amount": 1},
                       headers=auth(p["viewer"])).status_code == 403


def test_unknown_fuel_supply_rejected():
    from budline.config import FarmFileError, parse_farm

    data = {"farm": {"name": "T", "lat": 46, "lon": -120},
            "blocks": [{"id": "a", "name": "A", "crop": "apple", "area_ha": 1,
                        "heaters": [{"id": "h", "kind": "propane", "count": 30, "area_ha": 1, "fuel_supply": "x"}]}]}
    with pytest.raises(FarmFileError, match="unknown supply"):
        parse_farm(data)


def test_ponds_feed_sprinklers(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        s.add(SupplyRow(farm_id=farm_id, code="upper-pond", kind="water", unit="m3", capacity=4800, low_mark=500))
        s.flush()
        ops.start_run(s, ops.EquipmentRef(farm_id, "b7", "z7a"), T0, "ana")
        ops.stop_run(s, ops.EquipmentRef(farm_id, "b7", "z7a"), T0 + timedelta(hours=5), "ana")
        lv = inventory.level(s, inventory.supply(s, farm_id, "upper-pond"), T0 + timedelta(hours=6))
    assert lv.on_hand == pytest.approx(4800 - 5 * 64)
