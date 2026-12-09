from datetime import timedelta

import pytest
from sqlalchemy import select

from budline import commands
from budline.db.models import CommandRow, EquipmentRow, FarmRow
from budline.engine import EvaluationContext, StageState, evaluate_block
from budline.operations import Conflict, EquipmentRef
from budline.telemetry import Report, equipment_for_controller, record
from tests.api_support import NOW, auth
from tests.factories import make_block, trailing_series


def ref(farm_id, code="wm-3", block="b7"):
    return EquipmentRef(farm_id, block, code)


def heard_from(db, minutes_ago=1, **kw):
    with db.transaction() as s:
        record(s, equipment_for_controller(s, "FT-2231"),
               [Report(NOW - timedelta(minutes=minutes_ago), False, **kw)])


@pytest.mark.parametrize(
    ("setup", "wind", "fragment"),
    [
        ({}, None, "no recent word"),
        ({"minutes_ago": 30}, None, "no recent word"),
        ({"fault": "OIL"}, None, "fault OIL"),
        ({"fuel_pct": 2}, None, "fuel at 2%"),
        ({}, 12.0, "lockout"),
    ],
)
def test_start_interlocks(farm_db, setup, wind, fragment):
    db, farm_id = farm_db
    if setup or wind is not None:
        heard_from(db, **setup)
    with db.transaction() as s:
        with pytest.raises(Conflict, match=fragment):
            commands.request(s, ref(farm_id), commands.Action.START, "ana", NOW, wind_mps=wind)


def test_no_controller_and_out_of_service(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        with pytest.raises(Conflict, match="no controller"):
            commands.request(s, ref(farm_id, "z7a"), commands.Action.STOP, "ana", NOW)
    heard_from(db)
    with db.transaction() as s:
        s.scalar(select(EquipmentRow).where(EquipmentRow.code == "wm-3")).out_of_service = True
        with pytest.raises(Conflict, match="out of service"):
            commands.request(s, ref(farm_id), commands.Action.START, "ana", NOW)


def test_newer_command_supersedes_and_poll_expires(farm_db):
    db, farm_id = farm_db
    heard_from(db)
    with db.transaction() as s:
        first = commands.request(s, ref(farm_id), commands.Action.START, "ana", NOW)
        second = commands.request(s, ref(farm_id), commands.Action.STOP, "ana", NOW + timedelta(minutes=1))
        assert first.status == "superseded"
        got = commands.poll(s, "FT-2231", NOW + timedelta(minutes=2))
        assert [c.id for c in got] == [second.id]
        assert second.status == "delivered"
        assert commands.poll(s, "FT-2231", NOW + timedelta(minutes=30)) == []
        assert second.status == "expired"
        assert commands.poll(s, "nobody", NOW) == []


def test_acknowledge(farm_db):
    db, farm_id = farm_db
    heard_from(db)
    with db.transaction() as s:
        cmd = commands.request(s, ref(farm_id), commands.Action.START, "ana", NOW, reason="cold")
        commands.poll(s, "FT-2231", NOW)
        done = commands.acknowledge(s, "FT-2231", cmd.id, False, NOW, "belt slipping")
        assert (done.status, done.reason) == ("failed", "cold; belt slipping")
        with pytest.raises(Conflict):
            commands.acknowledge(s, "FT-2231", cmd.id, True, NOW)
        with pytest.raises(LookupError):
            commands.acknowledge(s, "OTHER", cmd.id, True, NOW)


def test_auto_commands_only_for_driven_kinds(farm_db):
    db, farm_id = farm_db
    heard_from(db)
    block = make_block(block_id="b7", wind_machines=(), stations=make_block().stations)
    from budline.equipment import WindMachine

    block = make_block(block_id="b7", wind_machines=(WindMachine("wm-3"),))
    stations = {"st-a": trailing_series("st-a", [0.4, -1.8], end=NOW, upper_delta=2.5, rh=85, wind=0.4)}
    a = evaluate_block(block, StageState("full_bloom"), stations, EvaluationContext(NOW))
    with db.transaction() as s:
        sent = commands.auto_commands(s, farm_id, [a], NOW)
        assert [(c.action, c.requested_by) for c in sent] == [("start", "engine")]


def test_operator_and_controller_api(env, farm_db):
    client, farm_id, p = env
    db, _ = farm_db
    heard_from(db)
    url = f"/farms/{farm_id}/blocks/b7/equipment/wm-3/command"
    r = client.post(url, json={"action": "start", "reason": "inversion 3C"}, headers=auth(p["operator"]))
    assert r.status_code == 201
    cid = r.json()["id"]
    assert client.post(url, json={"action": "start"}, headers=auth(p["viewer"])).status_code == 404
    tok = client.post(f"/farms/{farm_id}/controllers/FT-2231/token", headers=auth(p["owner"])).json()["token"]
    polled = client.get("/controllers/FT-2231/commands", headers=auth(tok)).json()
    assert [c["id"] for c in polled] == [cid]
    ack = client.post(f"/controllers/FT-2231/commands/{cid}/ack", json={"ok": True}, headers=auth(tok))
    assert ack.status_code == 204
    again = client.post(f"/controllers/FT-2231/commands/{cid}/ack", json={"ok": True}, headers=auth(tok))
    assert again.status_code == 409
    assert client.get("/controllers/FT-2231/commands", headers=auth(p["owner"])).status_code == 404


def test_auto_control_flag_from_farm_file(farm_db, hillside_farm):
    db, farm_id = farm_db
    with db.transaction() as s:
        assert s.get(FarmRow, farm_id).auto_control is False
        assert s.scalars(select(CommandRow)).all() == []
