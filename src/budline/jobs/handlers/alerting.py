from __future__ import annotations

from budline.alerts import AlertKind, due_escalations, frost_signals, reconcile, station_signals
from budline.alerts.channels import Transport
from budline.alerts.sender import SendPolicy, send_due
from budline.evaluation import evaluate_farm
from budline.jobs.handlers.common import SEND_DELIVERIES, changes, farm_of, wants_send
from budline.jobs.worker import JobContext
from budline.stations.health import station_health


def _kick_sender(ctx: JobContext, outcomes) -> None:
    if wants_send(outcomes):
        ctx.enqueue(SEND_DELIVERIES, {}, dedupe_key="send", priority=10)


def run_evaluate_farm(ctx: JobContext) -> dict:
    farm = farm_of(ctx)
    results = evaluate_farm(ctx.session, farm.id, ctx.now)
    assessments = [a for a, _ in results]
    outcomes = reconcile(ctx.session, farm.id, frost_signals(assessments), ctx.now, kinds=[AlertKind.FROST])
    _kick_sender(ctx, outcomes)
    return {
        "blocks": len(results),
        "levels": {a.block_id: a.level.label for a in assessments},
        "alerts": changes(outcomes),
    }


def run_station_check(ctx: JobContext) -> dict:
    farm = farm_of(ctx)
    health = station_health(ctx.session, farm.id, ctx.now)
    outcomes = reconcile(ctx.session, farm.id, station_signals(health), ctx.now, kinds=[AlertKind.STATION])
    _kick_sender(ctx, outcomes)
    return {"stations": {h.code: h.status.value for h in health}, "alerts": changes(outcomes)}


def run_escalations(ctx: JobContext) -> dict:
    farm = farm_of(ctx)
    outcomes = due_escalations(ctx.session, farm.id, ctx.now)
    _kick_sender(ctx, outcomes)
    return {"escalated": [o.alert.subject for o in outcomes]}


def make_sender(transports: dict[str, Transport], policy: SendPolicy | None = None):
    def run_send_deliveries(ctx: JobContext) -> dict:
        report = send_due(ctx.session, ctx.now, transports, policy)
        return {
            "sent": report.sent,
            "failed": report.failed,
            "deferred": report.deferred,
            "gave_up": report.gave_up,
            "no_transport": report.no_transport,
        }

    return run_send_deliveries
