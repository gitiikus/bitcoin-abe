from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from budline.engine import Assessment, RiskLevel
from budline.stations.health import HealthStatus, StationHealth
from budline.units import c_to_f, delta_c_to_f


@dataclass(frozen=True, slots=True)
class Formatter:
    units: str = "C"

    def temp(self, celsius: float) -> str:
        if self.units == "F":
            return f"{c_to_f(celsius):.0f}F"
        return f"{celsius:.1f}C"

    def delta(self, celsius: float) -> str:
        if self.units == "F":
            return f"{delta_c_to_f(celsius):+.0f}F"
        return f"{celsius:+.1f}C"


CELSIUS = Formatter("C")

LEVEL_WORDS = {
    "en": {0: "CLEAR", 1: "WATCH", 2: "WARNING", 3: "CRITICAL", 4: "DAMAGE LIKELY"},
    "es": {0: "SIN RIESGO", 1: "VIGILAR", 2: "AVISO", 3: "CRITICO", 4: "DAÑO PROBABLE"},
}

PHRASES = {
    "en": {
        "canopy": "canopy {t}",
        "t10": "T10 {t}",
        "t10_at": "T10 {t} at {stage}",
        "low": "low may reach {t}",
        "start": "start {items}",
        "silent": "silent {m} min",
        "battery": "battery {v}V",
        "ack": "reply ACK {id}",
        "clear": "CLEAR",
        "status": {"offline": "offline", "stale": "stale", "low_battery": "low battery"},
        "fuel": "fuel {p}%",
        "engine": "engine {t}",
        "fault": "fault {f}",
        "quiet_controller": "no report for {m} min while running",
        "supply": "{s} down to {n} {u} ({p}%)",
    },
    "es": {
        "canopy": "copa {t}",
        "t10": "T10 {t}",
        "t10_at": "T10 {t} en {stage}",
        "low": "mínima posible {t}",
        "start": "encender {items}",
        "silent": "sin datos {m} min",
        "battery": "batería {v}V",
        "ack": "responda ACK {id}",
        "clear": "SIN RIESGO",
        "status": {"offline": "fuera de línea", "stale": "datos atrasados", "low_battery": "batería baja"},
        "fuel": "combustible {p}%",
        "engine": "motor {t}",
        "fault": "falla {f}",
        "quiet_controller": "sin reporte hace {m} min y encendido",
        "supply": "{s} bajó a {n} {u} ({p}%)",
    },
}


def supported(lang: str) -> str:
    return lang if lang in PHRASES else "en"


def level_word(level: int, lang: str = "en") -> str:
    return LEVEL_WORDS[supported(lang)][int(RiskLevel(level))]


def frost_facts(a: Assessment, stage_label: str | None = None) -> dict[str, Any]:
    return {
        "canopy_c": a.canopy.temp_c,
        "t10_c": a.threshold.t10_c,
        "stage": stage_label,
        "projected_c": a.projected_min_c,
        "starts": sorted(a.to_start()),
    }


def station_facts(h: StationHealth) -> dict[str, Any]:
    return {
        "status": h.status.value,
        "minutes_silent": None if h.status is HealthStatus.LOW_BATTERY else h.minutes_silent,
        "battery_v": h.battery_v,
    }


def _supply(p: dict, facts: Mapping[str, Any], fmt: Formatter) -> list[str]:
    on_hand = f"{facts.get('on_hand', 0):.0f}"
    return [p["supply"].format(s=facts.get("supply"), n=on_hand, u=facts.get("unit", ""), p=facts.get("pct", 0))]


def _equipment(p: dict, facts: Mapping[str, Any], fmt: Formatter) -> list[str]:
    parts = []
    if facts.get("fault"):
        parts.append(p["fault"].format(f=facts["fault"]))
    if facts.get("fuel_pct") is not None:
        parts.append(p["fuel"].format(p=f"{facts['fuel_pct']:.0f}"))
    if facts.get("engine_temp_c") is not None:
        parts.append(p["engine"].format(t=fmt.temp(facts["engine_temp_c"])))
    if facts.get("silent_min") is not None:
        parts.append(p["quiet_controller"].format(m=facts["silent_min"]))
    return parts


def _station(p: dict, facts: Mapping[str, Any], fmt: Formatter) -> list[str]:
    parts = [p["status"].get(facts.get("status"), facts.get("status", ""))]
    if facts.get("minutes_silent") is not None:
        parts.append(p["silent"].format(m=facts["minutes_silent"]))
    if facts.get("battery_v") is not None:
        parts.append(p["battery"].format(v=f"{facts['battery_v']:.1f}"))
    return parts


def _frost(p: dict, facts: Mapping[str, Any], fmt: Formatter) -> list[str]:
    parts = []
    if facts.get("canopy_c") is not None:
        parts.append(p["canopy"].format(t=fmt.temp(facts["canopy_c"])))
    if facts.get("t10_c") is not None:
        key = "t10_at" if facts.get("stage") else "t10"
        parts.append(p[key].format(t=fmt.temp(facts["t10_c"]), stage=facts.get("stage")))
    if facts.get("projected_c") is not None:
        parts.append(p["low"].format(t=fmt.temp(facts["projected_c"])))
    if facts.get("starts"):
        parts.append(p["start"].format(items=", ".join(facts["starts"])))
    return parts


RENDERERS = {"frost": (_frost, "; "), "station": (_station, ", "), "equipment": (_equipment, "; "),
             "supply": (_supply, "; ")}


def summary(kind: str, facts: Mapping[str, Any], fmt: Formatter = CELSIUS, lang: str = "en") -> str:
    render, sep = RENDERERS.get(kind, RENDERERS["frost"])
    return sep.join(render(PHRASES[supported(lang)], facts, fmt))


def alert_text(
    alert_id: int,
    subject: str,
    level: int,
    kind: str,
    facts: Mapping[str, Any],
    resolved: bool = False,
    fmt: Formatter = CELSIUS,
    lang: str = "en",
) -> str:
    body = summary(kind, facts, fmt, lang)
    p = PHRASES[supported(lang)]
    if resolved:
        return f"{p['clear']} {subject}: {body}"
    return f"{level_word(level, lang)} {subject}: {body} ({p['ack'].format(id=alert_id)})"


def webhook_body(alert_id: int, subject: str, kind: str, level: int, facts: Mapping[str, Any], resolved: bool) -> str:
    return json.dumps(
        {
            "alert_id": alert_id,
            "subject": subject,
            "kind": kind,
            "level": RiskLevel(level).label,
            "resolved": resolved,
            "facts": dict(facts),
            "summary": summary(kind, facts),
        },
        sort_keys=True,
    )
