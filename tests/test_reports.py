import csv
import io
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from budline import operations as ops
from budline.db.models import AssessmentRow, BlockRow
from budline.engine import RiskLevel
from budline.reports import (
    Point,
    Prices,
    clipped_hours,
    detect_events,
    equipment_use,
    events_csv,
    farm_events,
    usage_csv,
)
from tests.api_support import NOW, auth

T0 = datetime(2025, 4, 12, 8, 0, tzinfo=UTC)


def pt(minutes, level, canopy=0.0, t10=-2.2, below=0, starts=()):
    return Point(T0 + timedelta(minutes=minutes), int(level), canopy, t10, below, tuple(starts))


def test_detect_events_groups_and_splits():
    pts = [
        pt(0, RiskLevel.WATCH),
        pt(5, RiskLevel.WARNING, -1.0, starts=["wm-3"]),
        pt(10, RiskLevel.CRITICAL, -2.0, below=0),
        pt(15, RiskLevel.DAMAGE_LIKELY, -3.0, below=35, starts=["z7a"]),
        pt(20, RiskLevel.WATCH, 1.0),
        pt(25, RiskLevel.WARNING, -0.5),
        pt(200, RiskLevel.WARNING, -0.6),
    ]
    events = detect_events("b7", pts)
    assert len(events) == 3
    first = events[0]
    assert (first.started_at, first.ended_at) == (T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
    assert first.peak_level is RiskLevel.DAMAGE_LIKELY
    assert first.damage_suspected
    assert first.min_canopy_c == -3.0
    assert first.min_margin_c == pytest.approx(-0.8)
    assert first.longest_below_t10_min == 35
    assert first.equipment_started == {"wm-3", "z7a"}
    assert first.samples == 3
    assert events[1].duration == timedelta(0)
    assert not events[2].damage_suspected


def test_detect_events_handles_missing_canopy():
    events = detect_events("b7", [pt(0, RiskLevel.WARNING, None), pt(5, RiskLevel.WARNING, -1.0)])
    assert events[0].min_canopy_c == -1.0


@pytest.mark.parametrize(
    ("start", "stop", "hours"),
    [(-60, 60, 1.0), (30, 90, 1.0), (30, None, 1.5), (200, 300, 0.0)],
)
def test_clipped_hours(start, stop, hours):
    lo, hi, now = T0, T0 + timedelta(hours=2), T0 + timedelta(hours=2)
    s = T0 + timedelta(minutes=start)
    e = T0 + timedelta(minutes=stop) if stop is not None else None
    assert clipped_hours(s, e, lo, hi, now) == pytest.approx(hours)


def _assessments(db, code, levels):
    with db.transaction() as s:
        pk = s.scalar(select(BlockRow.id).where(BlockRow.code == code))
        for i, lvl in enumerate(levels):
            s.add(AssessmentRow(block_id=pk, evaluated_at=T0 + timedelta(minutes=5 * i), level=int(lvl),
                                canopy_temp_c=-1.0 - i * 0.1, t10_c=-2.2, projected_min_c=None,
                                payload={"minutes_below_t10": 0, "decisions": {"wm-3": {"verdict": "start"}}}))


def test_farm_events_from_db(farm_db):
    db, farm_id = farm_db
    _assessments(db, "b7", [RiskLevel.CLEAR, RiskLevel.WARNING, RiskLevel.CRITICAL, RiskLevel.WATCH])
    _assessments(db, "c2", [RiskLevel.WARNING])
    with db.transaction() as s:
        events = farm_events(s, farm_id, T0 - timedelta(hours=1), T0 + timedelta(hours=1))
    assert [(e.block, e.peak_level) for e in events] == [("c2", RiskLevel.WARNING), ("b7", RiskLevel.CRITICAL)]
    assert events[1].equipment_started == {"wm-3"}
    text = events_csv(events)
    rows = list(csv.DictReader(io.StringIO(text)))
    assert rows[1]["block"] == "b7"
    assert rows[1]["peak"] == "critical"
    assert rows[1]["equipment_started"] == "wm-3"


def test_equipment_use_totals(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        ops.start_run(s, ops.EquipmentRef(farm_id, "b7", "wm-3"), T0, "ana")
        ops.stop_run(s, ops.EquipmentRef(farm_id, "b7", "wm-3"), T0 + timedelta(hours=3), "ana")
        ops.start_run(s, ops.EquipmentRef(farm_id, "b7", "z7a"), T0, "ana")
        ops.start_run(s, ops.EquipmentRef(farm_id, "c2", "c2-stacks"), T0 + timedelta(hours=1), "ana")
        ops.stop_run(s, ops.EquipmentRef(farm_id, "c2", "c2-stacks"), T0 + timedelta(hours=2), "ana")
        rows = {u.equipment: u for u in equipment_use(s, farm_id, T0, T0 + timedelta(days=1), T0 + timedelta(hours=4))}
    wm, z, h = rows["wm-3"], rows["z7a"], rows["c2-stacks"]
    assert wm.hours == pytest.approx(3) and wm.kwh == pytest.approx(246) and wm.fuel == 0
    assert z.still_running and z.hours == pytest.approx(4) and z.water_m3 == pytest.approx(256)
    assert h.fuel == pytest.approx(90 * 2.6) and h.fuel_unit == "L"
    prices = Prices(diesel_per_l=1.1, kwh=0.12, water_per_m3=0.05)
    assert wm.cost(prices) == pytest.approx(29.52)
    out = list(csv.DictReader(io.StringIO(usage_csv(rows.values(), prices))))
    assert {r["equipment"]: r["still_running"] for r in out} == {"wm-3": "", "z7a": "yes", "c2-stacks": ""}


def test_report_endpoints(env, farm_db):
    client, farm_id, p = env
    db, _ = farm_db
    _assessments(db, "b7", [RiskLevel.WARNING, RiskLevel.CRITICAL])
    _assessments(db, "c2", [RiskLevel.WARNING])
    q = {"from": (NOW - timedelta(days=5)).isoformat(), "to": NOW.isoformat()}
    owner = client.get(f"/farms/{farm_id}/reports/frost-events", params=q, headers=auth(p["owner"])).json()
    assert {e["block"] for e in owner} == {"b7", "c2"}
    op = client.get(f"/farms/{farm_id}/reports/frost-events", params=q, headers=auth(p["operator"])).json()
    assert {e["block"] for e in op} == {"b7"}
    text = client.get(f"/farms/{farm_id}/reports/frost-events", params={**q, "format": "csv"},
                      headers=auth(p["owner"]))
    assert text.headers["content-type"].startswith("text/csv")
    assert text.text.startswith("block,started")
    eq = client.get(f"/farms/{farm_id}/reports/equipment", params=q, headers=auth(p["owner"]))
    assert eq.json() == []


@pytest.mark.parametrize(
    "params",
    [{"from": "2025-04-01T00:00:00"}, {"from": "2024-01-01T00:00:00Z"}, {"from": "2025-04-14T00:00:00Z"}],
)
def test_report_window_validation(env, params):
    client, farm_id, p = env
    r = client.get(f"/farms/{farm_id}/reports/equipment", params=params, headers=auth(p["owner"]))
    assert r.status_code == 422
