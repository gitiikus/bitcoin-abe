from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from budline.alerts import AlertKind, open_alerts
from budline.alerts.messages import summary
from budline.db.models import AuditRow, EquipmentRow, EquipmentRunRow, JobRow, TelemetryRow
from budline.engine import RiskLevel
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import EQUIPMENT_CHECK, build_registry
from budline.telemetry import Report, RunChange, TelemetryLimits, equipment_for_controller, equipment_signals, record
from tests.api_support import NOW, auth

T0 = datetime(2025, 4, 13, 9, 0, tzinfo=UTC)


def rep(minutes, running=True, **kw):
    return Report(T0 + timedelta(minutes=minutes), running, **kw)


def wm3(s):
    return equipment_for_controller(s, "FT-2231")


def runs(s):
    return s.scalars(select(EquipmentRunRow).order_by(EquipmentRunRow.started_at)).all()


def test_controller_lookup(farm_db):
    db, _ = farm_db
    with db.transaction() as s:
        assert wm3(s).code == "wm-3"
        assert equipment_for_controller(s, "nope") is None
        wm3(s).retired_at = T0
        assert wm3(s) is None


def test_running_report_opens_and_stopped_closes_run(farm_db):
    db, _ = farm_db
    with db.transaction() as s:
        r1 = record(s, wm3(s), [rep(0, rpm=600, fuel_pct=80)])
        assert r1.run_change is RunChange.OPENED
        r2 = record(s, wm3(s), [rep(5, rpm=610), rep(10, rpm=615)])
        assert r2.run_change is RunChange.NONE
        r3 = record(s, wm3(s), [rep(15, running=False)])
        assert r3.run_change is RunChange.CLOSED
        (run,) = runs(s)
        assert (run.started_by, run.started_at, run.stopped_at) == ("controller", T0, T0 + timedelta(minutes=15))
        assert run.stop_reason == "controller reported stopped"
        assert [a.action for a in s.scalars(select(AuditRow).order_by(AuditRow.id))] == [
            "equipment.start", "equipment.stop"]


def test_low_rpm_counts_as_stopped(farm_db):
    db, _ = farm_db
    with db.transaction() as s:
        assert record(s, wm3(s), [rep(0, rpm=50)]).run_change is RunChange.NONE
        assert runs(s) == []


def test_replayed_old_reports_do_not_reopen(farm_db):
    db, _ = farm_db
    with db.transaction() as s:
        record(s, wm3(s), [rep(0), rep(10, running=False)])
        late = record(s, wm3(s), [rep(5)])
        assert late.out_of_order == 1
        assert late.run_change is RunChange.NONE
        assert len(runs(s)) == 1
        assert len(s.scalars(select(TelemetryRow)).all()) == 3


def test_fault_reason_closes_run(farm_db):
    db, _ = farm_db
    with db.transaction() as s:
        record(s, wm3(s), [rep(0), rep(3, running=False, fault="OIL_PRESSURE")])
        assert runs(s)[0].stop_reason == "OIL_PRESSURE"


def test_running_while_out_of_service_is_noted(farm_db):
    db, _ = farm_db
    with db.transaction() as s:
        wm3(s).out_of_service = True
        assert record(s, wm3(s), [rep(0)]).notes == ["running while marked out of service"]


@pytest.mark.parametrize(
    ("report", "now_offset", "level", "fragment"),
    [
        (dict(fuel_pct=15), 0, RiskLevel.WARNING, "fuel 15%"),
        (dict(fuel_pct=5), 0, RiskLevel.CRITICAL, "fuel 5%"),
        (dict(engine_temp_c=110), 0, RiskLevel.WARNING, "engine 110.0C"),
        (dict(fault="BELT"), 0, RiskLevel.CRITICAL, "fault BELT"),
        (dict(), 25, RiskLevel.WARNING, "no report for 25 min"),
    ],
)
def test_equipment_signals(farm_db, report, now_offset, level, fragment):
    db, farm_id = farm_db
    with db.transaction() as s:
        record(s, wm3(s), [rep(0, **report)])
        sigs = equipment_signals(s, farm_id, T0 + timedelta(minutes=now_offset))
    assert len(sigs) == 1
    assert sigs[0].subject == "equipment:wm-3"
    assert sigs[0].level is level
    assert fragment in sigs[0].summary


def test_healthy_machine_raises_nothing(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        record(s, wm3(s), [rep(0, fuel_pct=70, engine_temp_c=85, rpm=600)])
        assert equipment_signals(s, farm_id, T0 + timedelta(minutes=2)) == []
        assert equipment_signals(s, farm_id, T0, TelemetryLimits(low_fuel_pct=75)) != []


def test_spanish_equipment_text():
    assert summary("equipment", {"fuel_pct": 6, "fault": "BELT"}, lang="es") == "falla BELT; combustible 6%"


def test_equipment_check_job_opens_alert(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        record(s, wm3(s), [rep(0, fuel_pct=6)])
        enqueue(s, EQUIPMENT_CHECK, {"farm_id": farm_id}, now=T0)
    Worker(db, build_registry(), clock=lambda: T0).drain()
    with db.transaction() as s:
        alerts = open_alerts(s, farm_id)
        assert alerts["equipment:wm-3"].kind == AlertKind.EQUIPMENT.value
        assert s.scalar(select(JobRow.status).where(JobRow.kind == EQUIPMENT_CHECK)) == "done"


def test_controller_api(env, farm_db):
    client, farm_id, p = env
    tok = client.post(f"/farms/{farm_id}/controllers/FT-2231/token", headers=auth(p["owner"])).json()["token"]
    body = {"reports": [{"reported_at": (NOW - timedelta(minutes=1)).isoformat(), "running": True, "rpm": 640}]}
    r = client.post("/controllers/FT-2231/telemetry", json=body, headers=auth(tok))
    assert r.status_code == 202
    assert r.json()["run"] == "opened"
    assert client.post("/controllers/OTHER/telemetry", json=body, headers=auth(tok)).status_code == 404
    station_tok = p["station"]
    assert client.post("/controllers/FT-2231/telemetry", json=body, headers=auth(station_tok)).status_code == 404
    future = {"reports": [{"reported_at": (NOW + timedelta(hours=1)).isoformat(), "running": False}]}
    assert client.post("/controllers/FT-2231/telemetry", json=future, headers=auth(tok)).status_code == 422
    for path in ("/controllers/NOPE/token", "/gadgets/FT-2231/token"):
        assert client.post(f"/farms/{farm_id}{path}", headers=auth(p["owner"])).status_code in (404, 422)


def test_controller_token_revoked_and_retired(env, farm_db):
    client, farm_id, p = env
    db, _ = farm_db
    issued = client.post(f"/farms/{farm_id}/controllers/FT-2231/token", headers=auth(p["owner"])).json()
    body = {"reports": [{"reported_at": NOW.isoformat(), "running": False}]}
    with db.transaction() as s:
        s.scalar(select(EquipmentRow).where(EquipmentRow.code == "wm-3")).retired_at = NOW
    assert client.post("/controllers/FT-2231/telemetry", json=body, headers=auth(issued["token"])).status_code == 401
    assert client.delete(f"/farms/{farm_id}/tokens/{issued['id']}", headers=auth(p["owner"])).status_code == 204
