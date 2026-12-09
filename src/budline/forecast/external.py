from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from budline.forecast.overnight import Projection
from budline.solar import Night
from budline.units import speed_to_mps, to_celsius

_DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$")


class ForecastError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class HourlyPoint:
    at: datetime
    temp_c: float | None = None
    dew_point_c: float | None = None
    wind_mps: float | None = None
    sky_pct: float | None = None


def parse_duration(text: str) -> timedelta:
    m = _DURATION.match(text)
    if not m or not any(m.groups()):
        raise ForecastError(f"bad ISO 8601 duration {text!r}")
    days, hours, minutes = (int(g or 0) for g in m.groups())
    return timedelta(days=days, hours=hours, minutes=minutes)


def expand_valid_times(values: Iterable[dict]) -> dict[datetime, float]:
    """NWS gives 'start/duration' spans. Spread each across the hours it covers."""
    out: dict[datetime, float] = {}
    for item in values:
        value = item.get("value")
        if value is None:
            continue
        start_txt, _, dur_txt = item["validTime"].partition("/")
        try:
            start = datetime.fromisoformat(start_txt)
        except ValueError:
            raise ForecastError(f"bad validTime {item['validTime']!r}") from None
        if start.tzinfo is None:
            raise ForecastError("validTime without an offset")
        span = parse_duration(dur_txt) if dur_txt else timedelta(hours=1)
        hours = max(1, int(span.total_seconds() // 3600))
        for h in range(hours):
            out[start + timedelta(hours=h)] = float(value)
    return out


def _uom(series: dict) -> str:
    return series.get("uom", "").split(":")[-1]


def _temps(series: dict | None) -> dict[datetime, float]:
    if not series:
        return {}
    raw = expand_valid_times(series.get("values", []))
    unit = {"degC": "C", "degF": "F", "K": "K"}.get(_uom(series), "C")
    return {k: to_celsius(v, unit) for k, v in raw.items()}


def _speeds(series: dict | None) -> dict[datetime, float]:
    if not series:
        return {}
    raw = expand_valid_times(series.get("values", []))
    unit = {"km_h-1": "km/h", "m_s-1": "m/s", "kn": "kt"}.get(_uom(series), "km/h")
    return {k: speed_to_mps(v, unit) for k, v in raw.items()}


def parse_nws_gridpoint(doc: dict) -> list[HourlyPoint]:
    props = doc.get("properties")
    if not isinstance(props, dict):
        raise ForecastError("not a gridpoint document: no properties")
    temp = _temps(props.get("temperature"))
    dew = _temps(props.get("dewpoint"))
    wind = _speeds(props.get("windSpeed"))
    sky = expand_valid_times(props.get("skyCover", {}).get("values", [])) if props.get("skyCover") else {}
    hours = sorted(set(temp) | set(dew) | set(wind))
    return [HourlyPoint(h, temp.get(h), dew.get(h), wind.get(h), sky.get(h)) for h in hours]


def fetch_json(url: str, timeout: float = 15.0, user_agent: str = "budline frost tooling") -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/geo+json", "User-Agent": user_agent})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise ForecastError(f"forecast service said {exc.code}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ForecastError(f"forecast service unreachable: {exc}") from None
    except ValueError:
        raise ForecastError("forecast service sent something that is not JSON") from None


def night_projection(points: Sequence[HourlyPoint], night: Night, bias_c: float = 0.0) -> Projection | None:
    """Lowest forecast hour in the night, nudged by the site's usual bias against the forecast.

    Gridded forecasts run warm in frost pockets, so callers pass a bias learned
    from past nights. The spread is wide on purpose: an hourly grid cell is not
    an orchard block.
    """
    temps = [p.temp_c for p in points if night.contains(p.at) and p.temp_c is not None]
    if len(temps) < 3:
        return None
    notes = []
    calm = [p for p in points if night.contains(p.at) and p.wind_mps is not None and p.wind_mps < 1.5]
    if calm and len(calm) >= len(temps) / 2:
        notes.append("forecast calm most of the night")
    clear = [p for p in points if night.contains(p.at) and p.sky_pct is not None and p.sky_pct < 25]
    if clear and len(clear) >= len(temps) / 2:
        notes.append("forecast clear skies")
    return Projection("external", min(temps) + bias_c, 1.2, tuple(notes))
