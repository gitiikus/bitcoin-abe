import io
import json
import logging
from datetime import UTC, datetime

import pytest

from budline import logs
from budline.config import Settings
from budline.jobs import PermanentError, Registry, Worker, enqueue
from tests.api_support import auth

T0 = datetime(2025, 4, 13, 9, 0, tzinfo=UTC)


@pytest.fixture
def captured():
    stream = io.StringIO()
    handler = logs.configure(Settings(logging={"level": "debug", "propagate": False}), stream)
    yield stream
    logging.getLogger("budline").removeHandler(handler)
    logging.getLogger("budline").propagate = True


def lines(stream):
    return [json.loads(x) for x in stream.getvalue().splitlines() if x.strip()]


def test_json_shape_and_extras(captured):
    logging.getLogger("budline.test").info("hello %s", "there", extra={"block": "b7", "temp_c": -1.5})
    (rec,) = lines(captured)
    assert rec["level"] == "info"
    assert rec["logger"] == "budline.test"
    assert rec["msg"] == "hello there"
    assert rec["block"] == "b7"
    assert rec["temp_c"] == -1.5
    assert rec["ts"].endswith("+00:00")
    assert "request_id" not in rec


def test_context_ids_and_exceptions(captured):
    with logs.bound(logs.request_id, "req-12345678"), logs.bound(logs.job_id, 42):
        try:
            raise ValueError("boom")
        except ValueError:
            logging.getLogger("budline.test").exception("went wrong")
    (rec,) = lines(captured)
    assert (rec["request_id"], rec["job_id"]) == ("req-12345678", 42)
    assert "ValueError: boom" in rec["exc"]
    assert logs.request_id.get() is None


def test_plain_formatter():
    stream = io.StringIO()
    handler = logs.configure(Settings(logging={"json_lines": False, "propagate": False}), stream)
    try:
        with logs.bound(logs.job_id, 7):
            logging.getLogger("budline.x").warning("careful", extra={"fuel_pct": 5})
    finally:
        logging.getLogger("budline").removeHandler(handler)
        logging.getLogger("budline").propagate = True
    assert stream.getvalue().strip() == "warning budline.x: careful  job_id=7 fuel_pct=5"


def test_level_from_settings_and_reconfigure_replaces_handler():
    root = logging.getLogger("budline")
    before = len(root.handlers)
    stream = io.StringIO()
    logs.configure(Settings(logging={"level": "warning", "propagate": False}), stream)
    handler = logs.configure(Settings(logging={"level": "warning", "propagate": False}), stream)
    try:
        assert len(root.handlers) == before + 1
        logging.getLogger("budline.y").info("quiet")
        logging.getLogger("budline.y").warning("loud")
        assert [r["msg"] for r in lines(stream)] == ["loud"]
    finally:
        root.removeHandler(handler)
        root.propagate = True
        root.setLevel(logging.NOTSET)


@pytest.mark.parametrize(
    ("incoming", "kept"),
    [("abc12345-XYZ", True), ("short", False), ("has space in it", False), ("x" * 80, False),
     ('"><script>', False), (None, False)],
)
def test_accept_request_id(incoming, kept):
    got = logs.accept_request_id(incoming)
    assert (got == incoming) is kept
    assert 8 <= len(got) <= 64


def test_settings_reject_unknown_level():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(logging={"level": "chatty"})


def test_request_id_round_trip_and_access_line(env, api, captured):
    _, farm_id, _ = env
    given = api.get(f"/farms/{farm_id}", "viewer", headers={"X-Request-ID": "trace-00001234"})
    assert given.headers["x-request-id"] == "trace-00001234"
    minted = api.get("/health")
    assert len(minted.headers["x-request-id"]) == 32
    junk = api.get("/health", headers={"X-Request-ID": "bad id!"})
    assert junk.headers["x-request-id"] != "bad id!"
    access = [r for r in lines(captured) if r["logger"] == "budline.api.access"]
    first = access[0]
    assert first["request_id"] == "trace-00001234"
    assert (first["method"], first["route"], first["status"]) == ("GET", "/farms/{farm_id}", 200)
    assert first["principal"] == "view@x"
    assert first["duration_ms"] >= 0
    assert "principal" not in access[1]


def test_domain_errors_still_map_to_status(env, api):
    _, farm_id, p = env
    assert api.post("/alerts/9999/ack", "owner").status_code == 404
    r = api.post(f"/farms/{farm_id}/blocks/b7/equipment/wm-3/start", "operator")
    assert r.status_code == 201
    assert api.post(f"/farms/{farm_id}/blocks/b7/equipment/wm-3/start", "operator").status_code == 409
    _ = auth


def test_worker_logs_carry_job_id(db, captured):
    reg = Registry()
    reg.register("fine")(lambda ctx: None)

    @reg.register("broken")
    def broken(ctx):
        raise RuntimeError("logger offline")

    @reg.register("hopeless")
    def hopeless(ctx):
        raise PermanentError("no such farm")

    with db.transaction() as s:
        ids = [enqueue(s, k, now=T0, max_attempts=3).id for k in ("fine", "broken", "hopeless")]
    Worker(db, reg, name="w1", clock=lambda: T0).drain()
    recs = [r for r in lines(captured) if r["logger"] == "budline.worker"]
    by_job = {}
    for r in recs:
        by_job.setdefault(r["job_id"], []).append(r)
    assert [r["msg"] for r in by_job[ids[0]]] == ["job started", "job done"]
    assert by_job[ids[0]][0]["worker"] == "w1"
    failed = by_job[ids[1]][-1]
    assert (failed["msg"], failed["level"], failed["status"]) == ("job failed", "error", "failed")
    assert "RuntimeError: logger offline" in failed["exc"]
    gave_up = by_job[ids[2]][-1]
    assert (gave_up["msg"], gave_up["level"], gave_up["status"]) == ("job gave up", "warning", "dead")
    assert logs.job_id.get() is None


def test_scheduler_loop_logs_and_survives_a_bad_tick(captured):
    from budline.jobs.scheduler import Scheduler

    class BrokenDb:
        def transaction(self):
            raise RuntimeError("db away")

    naps = []
    Scheduler().run_forever(BrokenDb(), lambda: T0, naps.append, lambda: len(naps) >= 2)
    errors = [r for r in lines(captured) if r["logger"] == "budline.scheduler"]
    assert [r["msg"] for r in errors] == ["scheduler tick failed"] * 2


def test_stop_on_signals():
    import signal

    from budline.cli.runners import stop_on_signals

    old = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        stop = stop_on_signals()
        assert not stop()
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        assert stop()
    finally:
        signal.signal(signal.SIGTERM, old[0])
        signal.signal(signal.SIGINT, old[1])


def test_failed_delivery_is_logged_not_collected(db, captured):
    from budline.alerts.channels import DeliveryFailed, Recorder
    from budline.alerts.sender import send_due
    from budline.engine import RiskLevel
    from tests.factories import farm_with_contacts, frost_signal_for, open_alerts_for

    farm = farm_with_contacts(db, dict(name="Ana", phone="+15095550101"))
    open_alerts_for(db, farm, T0, frost_signal_for("b7", RiskLevel.WARNING))
    with db.transaction() as s:
        report = send_due(s, T0, {"sms": Recorder("sms", fail_with=DeliveryFailed("gateway 503"))})
    assert not hasattr(report, "errors")
    (rec,) = [r for r in lines(captured) if r["logger"] == "budline.alerts.sender"]
    assert (rec["channel"], rec["attempts"], rec["final"], rec["error"]) == ("sms", 1, False, "gateway 503")


def test_metrics_families_have_type_lines_and_durations():
    from budline.api.metrics import family
    from budline.api.middleware import RequestCounter

    expected = ["# TYPE x_total counter", 'x_total{a="1",b="2"} 3']
    assert family("x_total", "counter", [(3, {"b": "2", "a": "1"})]) == expected
    c = RequestCounter()
    c.add("/health", 200, 0.25)
    c.add("/health", 200, 0.5)
    assert c.seconds == {"/health": 0.75}
    assert c.by_route[("/health", 200)] == 2
