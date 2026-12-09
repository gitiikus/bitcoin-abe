import json
import threading
from datetime import UTC, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from sqlalchemy import select

from budline.alerts import AlertKind, Signal, reconcile
from budline.alerts.channels import DeliveryFailed, Recorder, SmsGateway, transports_from_settings
from budline.alerts.sender import QuietHours, SendPolicy, handle_inbound_sms, send_due
from budline.config import Settings
from budline.db.models import AlertRow, ContactRow, DeliveryRow, FarmRow
from budline.engine import RiskLevel
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import SEND_DELIVERIES, build_registry

T0 = datetime(2025, 4, 13, 9, 0, tzinfo=UTC)


@pytest.fixture
def farm(db):
    with db.transaction() as s:
        f = FarmRow(name="F", lat=47, lon=-120, timezone="America/Los_Angeles")
        s.add(f)
        s.flush()
        s.add(ContactRow(farm_id=f.id, name="Ana", phone="+1 (509) 555-0101", email="ana@example.org"))
        return f.id


def open_alert(db, farm, level=RiskLevel.WARNING, at=T0):
    with db.transaction() as s:
        out = reconcile(s, farm, [Signal("block:b7", AlertKind.FROST, level, "canopy -1.9C", "b7")], at)
        return out[0].alert.id


def statuses(db):
    with db.transaction() as s:
        return sorted((d.channel, d.status) for d in s.scalars(select(DeliveryRow)))


def test_send_due_uses_matching_transports(db, farm):
    open_alert(db, farm)
    sms, mail = Recorder("sms"), Recorder("email")
    with db.transaction() as s:
        report = send_due(s, T0, {"sms": sms, "email": mail})
    assert report.sent == 2
    assert sms.sent[0][0] == "+1 (509) 555-0101"
    assert mail.sent[0][1] == "Frost alert: block:b7"
    assert statuses(db) == [("email", "sent"), ("sms", "sent")]


def test_missing_transport_leaves_pending(db, farm):
    open_alert(db, farm)
    with db.transaction() as s:
        report = send_due(s, T0, {"sms": Recorder("sms")})
    assert report.no_transport == 1
    assert statuses(db) == [("email", "pending"), ("sms", "sent")]


def test_retry_with_backoff_then_give_up(db, farm):
    open_alert(db, farm)
    flaky = Recorder("sms", fail_with=DeliveryFailed("503"))
    policy = SendPolicy(max_attempts=2, retry_after=timedelta(minutes=1))
    with db.transaction() as s:
        assert send_due(s, T0, {"sms": flaky}, policy).failed == 1
        assert send_due(s, T0 + timedelta(seconds=30), {"sms": flaky}, policy).failed == 0
        report = send_due(s, T0 + timedelta(minutes=1), {"sms": flaky}, policy)
        assert report.gave_up == 1
        d = s.scalar(select(DeliveryRow).where(DeliveryRow.channel == "sms"))
        assert (d.status, d.attempts, d.error) == ("failed", 2, "503")


def test_non_retryable_failure(db, farm):
    open_alert(db, farm)
    with db.transaction() as s:
        report = send_due(s, T0, {"email": Recorder("email", fail_with=DeliveryFailed("refused", retry=False))})
        assert report.gave_up == 1


def test_acknowledged_alert_skips_but_clear_still_goes(db, farm):
    alert_id = open_alert(db, farm)
    with db.transaction() as s:
        s.get(AlertRow, alert_id).acknowledged_at = T0
        for d in s.scalars(select(DeliveryRow)):
            d.body = "CLEAR block:b7" if d.channel == "sms" else d.body
    with db.transaction() as s:
        assert send_due(s, T0, {"sms": Recorder("sms"), "email": Recorder("email")}).sent == 1
    assert statuses(db) == [("email", "skipped"), ("sms", "sent")]


def test_quiet_hours_defer_lower_levels(db, farm):
    open_alert(db, farm, RiskLevel.WARNING)
    quiet = SendPolicy(quiet=QuietHours(time(22, 0), time(5, 30)))
    with db.transaction() as s:
        report = send_due(s, T0, {"sms": Recorder("sms"), "email": Recorder("email")}, quiet)
        assert report.deferred == 2
        d = s.scalar(select(DeliveryRow))
        assert d.next_attempt_at == datetime(2025, 4, 13, 12, 30, tzinfo=UTC)


def test_quiet_hours_bypassed_for_critical(db, farm):
    open_alert(db, farm, RiskLevel.CRITICAL)
    quiet = SendPolicy(quiet=QuietHours(time(22, 0), time(5, 30)))
    with db.transaction() as s:
        assert send_due(s, T0, {"sms": Recorder("sms"), "email": Recorder("email")}, quiet).sent == 2


@pytest.mark.parametrize(
    ("start", "end", "at", "inside"),
    [(time(22), time(6), time(23), True), (time(22), time(6), time(3), True), (time(22), time(6), time(12), False),
     (time(1), time(4), time(2), True), (time(1), time(4), time(5), False)],
)
def test_quiet_window(start, end, at, inside):
    assert QuietHours(start, end).contains(datetime(2025, 4, 13, at.hour, tzinfo=UTC)) is inside


def test_per_address_rate_limit(db, farm):
    open_alert(db, farm)
    sms = Recorder("sms")
    policy = SendPolicy(per_address_limit=1)
    with db.transaction() as s:
        send_due(s, T0, {"sms": sms}, policy)
        reconcile(s, farm, [Signal("block:b8", AlertKind.FROST, RiskLevel.WARNING, "x", "b8")], T0)
        report = send_due(s, T0 + timedelta(minutes=1), {"sms": sms}, policy)
        assert report.deferred == 1
        assert len(sms.sent) == 1


@pytest.mark.parametrize("text", ["ACK {id}", "ack{id}", "ok #{id} thanks", "Got it {id}"])
def test_inbound_ack(db, farm, text):
    alert_id = open_alert(db, farm)
    with db.transaction() as s:
        res = handle_inbound_sms(s, "5095550101", text.format(id=alert_id), T0)
        assert res.matched and res.alert_id == alert_id
        assert s.get(AlertRow, alert_id).acknowledged_by == "Ana"


def test_inbound_rejections(db, farm):
    alert_id = open_alert(db, farm)
    with db.transaction() as s:
        assert not handle_inbound_sms(s, "5095550101", "what is going on", T0).matched
        assert "No alert" in handle_inbound_sms(s, "5095550101", "ACK 999", T0).reply
        stranger = handle_inbound_sms(s, "+15095559999", f"ACK {alert_id}", T0)
        assert not stranger.matched
        s.get(AlertRow, alert_id).resolved_at = T0
        assert "already cleared" in handle_inbound_sms(s, "5095550101", f"ACK {alert_id}", T0).reply


class _Gateway(BaseHTTPRequestHandler):
    calls: list = []
    status = 200

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Gateway.calls.append((self.headers["Authorization"], body))
        self.send_response(_Gateway.status)
        self.end_headers()
        self.wfile.write(json.dumps({"id": "msg-77"}).encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def gateway():
    server = HTTPServer(("127.0.0.1", 0), _Gateway)
    _Gateway.calls = []
    _Gateway.status = 200
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_port}/send"
    server.shutdown()


def test_sms_gateway_posts_json(gateway):
    gw = SmsGateway(gateway, "k3y")
    assert gw.send("+15095550101", "hello " * 100, "s") == "msg-77"
    auth, body = _Gateway.calls[0]
    assert auth == "Bearer k3y"
    assert body["to"] == "+15095550101"
    assert len(body["body"]) == gw.max_chars


@pytest.mark.parametrize(("code", "retry"), [(500, True), (429, True), (400, False)])
def test_sms_gateway_errors(gateway, code, retry):
    _Gateway.status = code
    with pytest.raises(DeliveryFailed) as exc:
        SmsGateway(gateway, "k").send("+1", "x", "s")
    assert exc.value.retry is retry


def test_sms_gateway_unreachable():
    with pytest.raises(DeliveryFailed, match="unreachable"):
        SmsGateway("http://127.0.0.1:9/send", "k", timeout=0.5).send("+1", "x", "s")


def test_transports_from_settings():
    assert transports_from_settings(Settings().alerts) == {}
    t = transports_from_settings(Settings(alerts={"sms_gateway_url": "http://x", "sms_api_key": "k",
                                                  "smtp_host": "mail"}).alerts)
    assert set(t) == {"sms", "email"}


def test_send_job_runs_through_worker(db, farm):
    open_alert(db, farm)
    sms = Recorder("sms")
    with db.transaction() as s:
        enqueue(s, SEND_DELIVERIES, {}, now=T0)
    Worker(db, build_registry({"sms": sms}), clock=lambda: T0).drain()
    assert len(sms.sent) == 1


def test_send_policy_from_settings():
    from budline.alerts.sender import send_policy_from_settings

    plain = send_policy_from_settings(Settings().alerts)
    assert plain.quiet is None
    p = send_policy_from_settings(
        Settings(alerts={"quiet_start": "21:30", "quiet_end": "05:00", "quiet_bypass_level": 4}).alerts
    )
    assert p.quiet.start == time(21, 30)
    assert p.quiet.bypass_from is RiskLevel.DAMAGE_LIKELY
