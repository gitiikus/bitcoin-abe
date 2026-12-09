from __future__ import annotations

from budline.alerts.channels import Transport
from budline.alerts.sender import SendPolicy
from budline.jobs.handlers.alerting import make_sender, run_escalations, run_evaluate_farm, run_station_check
from budline.jobs.handlers.common import ESCALATE, EVALUATE_FARM, INGEST_FILE, SEND_DELIVERIES, STATION_CHECK
from budline.jobs.handlers.ingest import run_ingest_file
from budline.jobs.worker import Registry


def build_registry(transports: dict[str, Transport] | None = None, send_policy: SendPolicy | None = None) -> Registry:
    reg = Registry()
    reg.register(EVALUATE_FARM)(run_evaluate_farm)
    reg.register(INGEST_FILE)(run_ingest_file)
    reg.register(STATION_CHECK)(run_station_check)
    reg.register(ESCALATE)(run_escalations)
    reg.register(SEND_DELIVERIES)(make_sender(transports or {}, send_policy))
    return reg


__all__ = [
    "ESCALATE",
    "EVALUATE_FARM",
    "INGEST_FILE",
    "SEND_DELIVERIES",
    "STATION_CHECK",
    "build_registry",
]
