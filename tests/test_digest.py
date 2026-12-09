from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select

from budline import operations as ops
from budline.alerts import acknowledge
from budline.alerts.channels import Recorder
from budline.alerts.messages import Formatter
from budline.alerts.sender import QuietHours, SendPolicy, send_due
from budline.db.models import AssessmentRow, BlockRow, ContactRow
from budline.engine import RiskLevel
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import NIGHT_DIGEST, build_registry
from budline.jobs.scheduler import Scheduler, Task
from budline.reports.digest import build_digest, queue_digest, render_digest
from budline.solar import Night
from tests.factories import frost_signal_for, open_alerts_for

NIGHT = Night(date(2025, 4, 12), datetime(2025, 4, 13, 2, 45, tzinfo=UTC), datetime(2025, 4, 13, 13, 18, tzinfo=UTC))
MORNING = datetime(2025, 4, 13, 14, 40, tzinfo=UTC)


def _cold_night(db, farm_id):
    with db.transaction() as s:
        b7 = s.scalar(select(BlockRow.id).where(BlockRow.code == "b7"))
        for i, (lvl, temp) in enumerate([(1, 0.5), (3, -1.9), (4, -2.6), (2, -1.2)]):
            s.add(
                AssessmentRow(
                    block_id=b7,
                    evaluated_at=NIGHT.sunset + timedelta(hours=4, minutes=10 * i),
                    level=lvl,
                    canopy_temp_c=temp,
                    t10_c=-2.2,
                    projected_min_c=None,
                    payload={"minutes_below_t10": 20 * (lvl == 4)},
                )
            )
        ops.start_run(s, ops.EquipmentRef(farm_id, "b7", "wm-3"), NIGHT.sunset + timedelta(hours=4), "ana")
        ops.stop_run(s, ops.EquipmentRef(farm_id, "b7", "wm-3"), NIGHT.sunrise - timedelta(minutes=18), "ana")
    (alert_id,) = open_alerts_for(db, farm_id, NIGHT.sunset + timedelta(hours=4, minutes=10),
                                  frost_signal_for("b7", RiskLevel.CRITICAL))
    with db.transaction() as s:
        acknowledge(s, alert_id, "ana", NIGHT.sunset + timedelta(hours=5))


def test_build_digest(farm_db):
    db, farm_id = farm_db
    _cold_night(db, farm_id)
    with db.transaction() as s:
        d = build_digest(s, farm_id, NIGHT, MORNING)
    assert d.worst is RiskLevel.DAMAGE_LIKELY
    assert not d.quiet
    b7 = d.blocks[0]
    assert (b7.block, b7.min_canopy_c, b7.longest_below_t10_min) == ("b7", -2.6, 20)
    assert b7.min_margin_c == pytest.approx(-0.4)
    assert b7.equipment_hours == {"wm-3": 6.2}
    assert (d.alerts_opened, d.alerts_acked) == (1, 1)
    assert d.blocks[1].min_canopy_c is None


def test_render_digest_languages(farm_db):
    db, farm_id = farm_db
    _cold_night(db, farm_id)
    with db.transaction() as s:
        d = build_digest(s, farm_id, NIGHT, MORNING)
    subject, body = render_digest(d)
    assert subject == "Hillside Orchards: frost night of 2025-04-12 (DAMAGE LIKELY)"
    assert "b7: DAMAGE LIKELY, low -2.6C, -0.4C to T10, 20 min under T10, ran wm-3 6.2h" in body
    assert "c2: CLEAR, no readings" in body
    assert body.endswith("1 alerts, 1 acknowledged")
    es_subject, es_body = render_digest(d, Formatter("F"), "es")
    assert es_subject.startswith("Hillside Orchards: noche de helada")
    assert "mínima 27F" in es_body


def test_quiet_night(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        d = build_digest(s, farm_id, NIGHT, MORNING)
    assert d.quiet
    assert render_digest(d)[1] == "Quiet night, nothing came close."


def test_queue_digest_only_opted_in_email_and_webhook(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        s.add_all(
            [
                ContactRow(farm_id=farm_id, name="A", phone="+15095550101", email="a@x.org", wants_digest=True),
                ContactRow(farm_id=farm_id, name="B", email="b@x.org"),
                ContactRow(farm_id=farm_id, name="C", webhook_url="https://c.example/h", wants_digest=True),
            ]
        )
    with db.transaction() as s:
        queued = queue_digest(s, farm_id, NIGHT, MORNING)
        assert sorted((d.channel, d.address) for d in queued) == [
            ("email", "a@x.org"),
            ("webhook", "https://c.example/h"),
        ]
        assert all(d.kind == "digest" and d.alert_id is None for d in queued)


def test_digest_deliveries_send_and_ignore_quiet_hours(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        s.add(ContactRow(farm_id=farm_id, name="A", email="a@x.org", wants_digest=True))
    with db.transaction() as s:
        queue_digest(s, farm_id, NIGHT, MORNING)
    mail = Recorder("email")
    policy = SendPolicy(quiet=QuietHours(time(0, 0), time(23, 59)))
    with db.transaction() as s:
        assert send_due(s, MORNING, {"email": mail}, policy).sent == 1
    assert mail.sent[0][1].startswith("Hillside Orchards: frost night")


def test_digest_job_waits_for_sunrise(farm_db):
    db, farm_id = farm_db
    early = datetime(2025, 4, 13, 12, 0, tzinfo=UTC)
    for at in (early, MORNING):
        with db.transaction() as s:
            enqueue(s, NIGHT_DIGEST, {"farm_id": farm_id}, now=at)
        Worker(db, build_registry(), clock=lambda at=at: at).drain()
    with db.transaction() as s:
        from budline.db.models import JobRow

        results = [j.result for j in s.scalars(select(JobRow).where(JobRow.kind == NIGHT_DIGEST))]
    assert results[0] == {"skipped": "night not over yet"}
    assert results[1]["night"] == "2025-04-12"


def test_scheduler_runs_digest_at_local_time(farm_db):
    db, farm_id = farm_db
    sched = Scheduler(tasks=[Task("digest", NIGHT_DIGEST, None, None, daily_at=time(7, 30), season_only=True)])

    def tick(at):
        with db.transaction() as s:
            return sched.tick(s, at).enqueued

    assert tick(datetime(2025, 4, 13, 14, 0, tzinfo=UTC)) == []
    assert tick(datetime(2025, 4, 13, 14, 31, tzinfo=UTC)) == [f"digest:{farm_id}"]
    assert tick(datetime(2025, 4, 13, 20, 0, tzinfo=UTC)) == []
    assert tick(datetime(2025, 8, 13, 14, 31, tzinfo=UTC)) == []
