import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from budline.alerts import AlertKind, Signal, due_escalations, reconcile
from budline.alerts.channels import DeliveryFailed, Webhook, transports_from_settings
from budline.alerts.messages import Formatter, alert_text, level_word, summary, webhook_body
from budline.api.routers.hooks import signature
from budline.config import Settings
from budline.db.models import ContactRow, DeliveryRow, FarmRow
from budline.engine import RiskLevel

T0 = datetime(2025, 4, 13, 9, 0, tzinfo=UTC)
FROST = {"canopy_c": -1.9, "t10_c": -2.2, "stage": "full bloom", "projected_c": -3.1, "starts": ["wm-3", "z7a"]}


@pytest.mark.parametrize(
    ("lang", "units", "expected"),
    [
        ("en", "C", "canopy -1.9C; T10 -2.2C at full bloom; low may reach -3.1C; start wm-3, z7a"),
        ("en", "F", "canopy 29F; T10 28F at full bloom; low may reach 26F; start wm-3, z7a"),
        ("es", "C", "copa -1.9C; T10 -2.2C en full bloom; mínima posible -3.1C; encender wm-3, z7a"),
    ],
)
def test_frost_summary_languages(lang, units, expected):
    assert summary("frost", FROST, Formatter(units), lang) == expected


def test_station_summary_languages():
    facts = {"status": "offline", "minutes_silent": 240, "battery_v": 12.1}
    assert summary("station", facts) == "offline, silent 240 min, battery 12.1V"
    assert summary("station", facts, lang="es") == "fuera de línea, sin datos 240 min, batería 12.1V"


def test_unknown_language_falls_back():
    assert level_word(3, "fr") == "CRITICAL"
    assert alert_text(7, "block:b7", 3, "frost", FROST, lang="de").startswith("CRITICAL")


def test_alert_text_spanish_and_clear():
    text = alert_text(7, "block:b7", 3, "frost", FROST, lang="es")
    assert text.startswith("CRITICO block:b7: copa")
    assert text.endswith("(responda ACK 7)")
    assert alert_text(7, "block:b7", 0, "frost", FROST, resolved=True).startswith("CLEAR block:b7")


def test_webhook_body_is_stable_json():
    body = json.loads(webhook_body(7, "block:b7", "frost", 3, FROST, False))
    assert body["level"] == "critical"
    assert body["facts"]["starts"] == ["wm-3", "z7a"]
    assert body["summary"].startswith("canopy")


@pytest.fixture
def farm(db):
    with db.transaction() as s:
        f = FarmRow(name="F", lat=47, lon=-120)
        s.add(f)
        s.flush()
        s.add_all([
            ContactRow(farm_id=f.id, name="Rosa", phone="+15095550150", language="es", units="F"),
            ContactRow(farm_id=f.id, name="Ops", webhook_url="https://ops.example/frost"),
            ContactRow(farm_id=f.id, name="Lead", email="lead@example.org", tier=2),
        ])
        return f.id


def test_each_contact_gets_their_own_rendering(db, farm):
    with db.transaction() as s:
        reconcile(s, farm, [Signal("block:b7", AlertKind.FROST, RiskLevel.WARNING, "x", "b7", facts=FROST)], T0)
        bodies = {d.channel: d.body for d in s.scalars(select(DeliveryRow))}
    assert bodies["sms"].startswith("AVISO block:b7: copa 29F")
    assert json.loads(bodies["webhook"])["kind"] == "frost"


def test_escalation_reuses_stored_facts(db, farm):
    from datetime import timedelta

    with db.transaction() as s:
        reconcile(s, farm, [Signal("block:b7", AlertKind.FROST, RiskLevel.WARNING, "x", "b7", facts=FROST)], T0)
        out = due_escalations(s, farm, T0 + timedelta(minutes=15))
        mail = [d for d in out[0].queued if d.channel == "email"][0]
    assert "low may reach -3.1C" in mail.body


def test_webhook_transport_signs_body(http_stub):
    http_stub.status = 204
    body = webhook_body(1, "block:b7", "frost", 2, FROST, False)
    assert Webhook("shh").send(http_stub.url + "/frost", body, "s") == "204"
    call = http_stub.calls[0]
    assert call.headers["x-budline-signature"] == signature("shh", call.raw)


@pytest.mark.parametrize(("code", "retry"), [(503, True), (410, False)])
def test_webhook_errors(http_stub, code, retry):
    http_stub.status = code
    with pytest.raises(DeliveryFailed) as exc:
        Webhook("shh").send(http_stub.url, "{}", "s")
    assert exc.value.retry is retry


def test_webhook_transport_from_settings():
    assert "webhook" in transports_from_settings(Settings(alerts={"webhook_secret": "x"}).alerts)
