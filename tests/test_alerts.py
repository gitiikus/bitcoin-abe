from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from budline.alerts import (
    AlertKind,
    AlertPolicy,
    Change,
    Signal,
    acknowledge,
    due_escalations,
    frost_signal,
    open_alerts,
    reconcile,
    station_signals,
)
from budline.db.models import AlertRow, ContactRow, DeliveryRow, FarmRow
from budline.engine import EvaluationContext, RiskLevel, StageState, evaluate_block
from budline.stations.health import HealthStatus, StationHealth
from tests.factories import FROST_NIGHT, make_block, trailing_series

T0 = datetime(2025, 4, 13, 9, 0, tzinfo=UTC)
POLICY = AlertPolicy(resolve_after=timedelta(minutes=30), escalate_after=timedelta(minutes=10))


@pytest.fixture
def farm(db):
    with db.transaction() as s:
        f = FarmRow(name="F", lat=47, lon=-120)
        s.add(f)
        s.flush()
        s.add_all(
            [
                ContactRow(farm_id=f.id, name="Ana", phone="+15095550101", tier=1),
                ContactRow(farm_id=f.id, name="Ben", email="ben@example.org", tier=1, blocks=["b9"]),
                ContactRow(farm_id=f.id, name="Cruz", phone="+15095550199", email="cruz@example.org", tier=2),
                ContactRow(farm_id=f.id, name="Dee", phone="+15095550142", tier=1, min_level=3),
            ]
        )
        return f.id


def sig(level, subject="block:b7", block="b7", summary="canopy -1.9C"):
    return Signal(subject, AlertKind.FROST, level, summary, block=block)


def run(db, farm, signals, at, **kw):
    with db.transaction() as s:
        return [(o.alert.subject, o.change, len(o.queued)) for o in reconcile(s, farm, signals, at, POLICY, **kw)]


def test_below_threshold_opens_nothing(db, farm):
    assert run(db, farm, [sig(RiskLevel.WATCH)], T0) == []


def test_open_notifies_matching_tier_one_contacts(db, farm):
    assert run(db, farm, [sig(RiskLevel.WARNING)], T0) == [("block:b7", Change.OPENED, 1)]
    with db.transaction() as s:
        d = s.scalar(select(DeliveryRow))
        assert d.address == "+15095550101"
        assert d.body.startswith("WARNING block:b7")
        assert "ACK" in d.body


def test_critical_reaches_high_threshold_contacts(db, farm):
    assert run(db, farm, [sig(RiskLevel.CRITICAL)], T0) == [("block:b7", Change.OPENED, 2)]


def test_block_scoped_contact(db, farm):
    out = run(db, farm, [sig(RiskLevel.WARNING, subject="block:b9", block="b9")], T0)
    assert out == [("block:b9", Change.OPENED, 2)]


def test_repeat_signal_is_unchanged_and_quiet(db, farm):
    run(db, farm, [sig(RiskLevel.WARNING)], T0)
    assert run(db, farm, [sig(RiskLevel.WARNING)], T0 + timedelta(minutes=5)) == [
        ("block:b7", Change.UNCHANGED, 0)
    ]


def test_escalation_renotifies_and_clears_ack(db, farm):
    run(db, farm, [sig(RiskLevel.WARNING)], T0)
    with db.transaction() as s:
        alert = s.scalar(select(AlertRow))
        acknowledge(s, alert.id, "ana", T0 + timedelta(minutes=2))
    out = run(db, farm, [sig(RiskLevel.CRITICAL)], T0 + timedelta(minutes=5))
    assert out == [("block:b7", Change.ESCALATED, 2)]
    with db.transaction() as s:
        alert = s.scalar(select(AlertRow))
        assert alert.acknowledged_at is None
        assert alert.peak_level == RiskLevel.CRITICAL


def test_resolve_needs_sustained_calm(db, farm):
    run(db, farm, [sig(RiskLevel.WARNING)], T0)
    assert run(db, farm, [sig(RiskLevel.CLEAR)], T0 + timedelta(minutes=10))[0][1] is Change.EASED
    assert run(db, farm, [sig(RiskLevel.WARNING)], T0 + timedelta(minutes=20))[0][1] is Change.ESCALATED
    run(db, farm, [sig(RiskLevel.CLEAR)], T0 + timedelta(minutes=25))
    assert run(db, farm, [sig(RiskLevel.CLEAR)], T0 + timedelta(minutes=40))[0][1] is Change.UNCHANGED
    out = run(db, farm, [sig(RiskLevel.CLEAR)], T0 + timedelta(minutes=56))
    assert out == [("block:b7", Change.RESOLVED, 1)]
    with db.transaction() as s:
        assert open_alerts(s, farm) == {}
        assert s.scalars(select(DeliveryRow.body)).all()[-1].startswith("CLEAR")


def test_missing_subject_winds_down(db, farm):
    run(db, farm, [sig(RiskLevel.WARNING)], T0)
    run(db, farm, [], T0 + timedelta(minutes=1))
    assert run(db, farm, [], T0 + timedelta(minutes=40))[0][1] is Change.RESOLVED


def test_kinds_limits_wind_down(db, farm):
    station = Signal("station:nw", AlertKind.STATION, RiskLevel.WARNING, "offline")
    run(db, farm, [station], T0)
    run(db, farm, [], T0 + timedelta(minutes=1), kinds=[AlertKind.FROST])
    run(db, farm, [], T0 + timedelta(hours=2), kinds=[AlertKind.FROST])
    with db.transaction() as s:
        assert "station:nw" in open_alerts(s, farm)


def test_acknowledge_skips_pending_deliveries(db, farm):
    run(db, farm, [sig(RiskLevel.CRITICAL)], T0)
    with db.transaction() as s:
        alert = s.scalar(select(AlertRow))
        acknowledge(s, alert.id, "dee", T0 + timedelta(minutes=1))
        assert {d.status for d in alert.deliveries} == {"skipped"}
        assert alert.acknowledged_by == "dee"
        with pytest.raises(LookupError):
            acknowledge(s, 999, "x", T0)


def test_escalation_ladder(db, farm):
    run(db, farm, [sig(RiskLevel.WARNING)], T0)
    with db.transaction() as s:
        assert due_escalations(s, farm, T0 + timedelta(minutes=5), POLICY) == []
        out = due_escalations(s, farm, T0 + timedelta(minutes=11), POLICY)
        assert [len(o.queued) for o in out] == [2]
        assert out[0].alert.tier_notified == 2
        assert due_escalations(s, farm, T0 + timedelta(minutes=15), POLICY) == []
        assert due_escalations(s, farm, T0 + timedelta(minutes=30), POLICY) == []


def test_acknowledged_alerts_do_not_escalate(db, farm):
    run(db, farm, [sig(RiskLevel.WARNING)], T0)
    with db.transaction() as s:
        acknowledge(s, s.scalar(select(AlertRow.id)), "ana", T0 + timedelta(minutes=1))
        assert due_escalations(s, farm, T0 + timedelta(minutes=30), POLICY) == []


def test_frost_signal_text():
    stations = {"st-a": trailing_series("st-a", [0.5, -1.8], upper_delta=2.5, rh=85)}
    a = evaluate_block(
        make_block(sprinkler_zones=()), StageState("full_bloom"), stations, EvaluationContext(T0 + timedelta(hours=2))
    )
    s = frost_signal(a, stage_label="full bloom")
    assert s.subject == "block:b7"
    assert s.kind is AlertKind.FROST
    assert "T10 -2.2C at full bloom" in s.summary


def test_station_signals():
    now = T0
    health = [
        StationHealth("a", HealthStatus.OFFLINE, now - timedelta(hours=4), 240, 12.1, 0, 0),
        StationHealth("b", HealthStatus.OK, now, 0, 12.8, 0, 0),
        StationHealth("c", HealthStatus.LOW_BATTERY, now, 2, 11.2, 1, 0),
    ]
    out = {s.subject: s for s in station_signals(health)}
    assert set(out) == {"station:a", "station:c"}
    assert out["station:a"].level is RiskLevel.WARNING
    assert "silent 240 min" in out["station:a"].summary
    assert "battery 11.2V" in out["station:c"].summary


def test_fahrenheit_messages():
    from budline.alerts.messages import Formatter, alert_text, summary

    stations = {"st-a": trailing_series("st-a", [0.5, -1.9], upper_delta=2.5, rh=85)}
    a = evaluate_block(make_block(), StageState("full_bloom"), stations, EvaluationContext(FROST_NIGHT))
    s = frost_signal(a)
    text = summary("frost", s.facts, Formatter("F"))
    assert "canopy 29F" in text
    assert "T10 28F" in text
    assert Formatter("F").delta(1.0) == "+2F"
    assert Formatter().delta(-0.25) == "-0.2C"
    assert alert_text(5, "block:b7", 4, "frost", {}).startswith("DAMAGE LIKELY block:b7")
