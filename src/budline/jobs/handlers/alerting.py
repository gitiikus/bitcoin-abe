from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta

from budline.alerts import AlertKind, AlertPolicy, Signal, due_escalations, frost_signals, reconcile, station_signals
from budline.alerts.channels import Transport
from budline.alerts.sender import SendPolicy, send_due
from budline.commands import auto_commands
from budline.evaluation import evaluate_farm
from budline.inventory import supply_signals
from budline.jobs.handlers.common import changes, farm_of, kick_sender
from budline.jobs.worker import JobContext
from budline.stations.health import HealthPolicy, station_health
from budline.telemetry import equipment_signals


def _kick_sender(ctx: JobContext, outcomes) -> None:
    if any(o.queued for o in outcomes):
        kick_sender(ctx)


def run_evaluate_farm(ctx: JobContext) -> dict:
    farm = farm_of(ctx)
    results = evaluate_farm(ctx.session, farm.id, ctx.now, settings=ctx.settings)
    assessments = [a for a, _ in results]
    outcomes = reconcile(ctx.session, farm.id, frost_signals(assessments), ctx.now, kinds=[AlertKind.FROST])
    _kick_sender(ctx, outcomes)
    sent = auto_commands(ctx.session, farm.id, assessments, ctx.now) if farm.auto_control else []
    return {
        "commands": [f"{c.action}:{c.equipment_id}" for c in sent],
        "blocks": len(results),
        "levels": {a.block_id: a.level.label for a in assessments},
        "alerts": changes(outcomes),
    }


def _check(ctx: JobContext, kind: AlertKind, signals: list[Signal], **extra) -> dict:
    farm = farm_of(ctx)
    outcomes = reconcile(ctx.session, farm.id, signals, ctx.now, kinds=[kind])
    _kick_sender(ctx, outcomes)
    return {**extra, "flagged": sorted(s.subject for s in signals), "alerts": changes(outcomes)}


def run_station_check(ctx: JobContext) -> dict:
    health = station_health(ctx.session, farm_of(ctx).id, ctx.now, HealthPolicy.from_settings(ctx.settings))
    return _check(ctx, AlertKind.STATION, station_signals(health), stations={h.code: h.status.value for h in health})


def run_equipment_check(ctx: JobContext) -> dict:
    return _check(ctx, AlertKind.EQUIPMENT, equipment_signals(ctx.session, farm_of(ctx).id, ctx.now))


def run_supply_check(ctx: JobContext) -> dict:
    return _check(ctx, AlertKind.SUPPLY, supply_signals(ctx.session, farm_of(ctx).id, ctx.now))


def run_escalations(ctx: JobContext) -> dict:
    farm = farm_of(ctx)
    policy = AlertPolicy(escalate_after=timedelta(minutes=ctx.settings.alerts.escalate_after_minutes))
    outcomes = due_escalations(ctx.session, farm.id, ctx.now, policy)
    _kick_sender(ctx, outcomes)
    return {"escalated": [o.alert.subject for o in outcomes]}


def make_sender(transports: dict[str, Transport], policy: SendPolicy | None = None):
    def run_send_deliveries(ctx: JobContext) -> dict:
        report = send_due(ctx.session, ctx.now, transports, policy)
        out = asdict(report)
        out["errors"] = out["errors"][:20]
        return out

    return run_send_deliveries
