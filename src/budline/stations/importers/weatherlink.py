from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from budline import units
from budline.stations.fields import compass_to_degrees, parse_number
from budline.stations.importers.base import ImportResult, RowError, localise
from budline.stations.readings import Reading

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})\s*([ap])m?$", re.IGNORECASE)


@dataclass
class WeatherLinkImporter:
    """Desktop WeatherLink 'Export Records' text: two stacked header lines, tab separated."""

    tz: ZoneInfo
    temp_unit: str = "F"
    speed_unit: str = "mph"
    name: str = "weatherlink"

    COLUMN_MAP = {
        "Temp Out": "air_temp_c",
        "Out Hum": "rh_pct",
        "Dew Pt.": "dew_point_c",
        "Wind Speed": "wind_speed_mps",
        "Wind Dir": "wind_dir_deg",
        "Leaf Wet 1": "leaf_wetness",
    }

    def parse(self, text: str, station_id: str) -> ImportResult:
        result = ImportResult(source=self.name)
        lines = [ln for ln in text.splitlines()]
        if len(lines) < 3:
            result.errors.append(RowError(1, "WeatherLink export needs two header lines"))
            return result
        delim = "\t" if "\t" in lines[0] else ","
        top = [c.strip() for c in lines[0].split(delim)]
        bottom = [c.strip() for c in lines[1].split(delim)]
        header = _stack(top, bottom)
        try:
            date_idx = header.index("Date")
            time_idx = header.index("Time")
        except ValueError:
            result.errors.append(RowError(1, "missing Date or Time column"))
            return result
        index = {name: i for i, name in enumerate(header)}

        last: datetime | None = None
        fold = 0
        for lineno, line in enumerate(lines[2:], start=3):
            if not line.strip():
                result.skipped += 1
                continue
            cells = [c.strip() for c in line.split(delim)]
            if len(cells) < len(header):
                result.errors.append(RowError(lineno, f"short row ({len(cells)} of {len(header)})"))
                continue
            naive = _parse_when(cells[date_idx], cells[time_idx])
            if naive is None:
                result.errors.append(RowError(lineno, f"bad date/time {cells[date_idx]} {cells[time_idx]}"))
                continue
            if last is not None and naive < last:
                fold = 1
            last = naive
            values = self._values(cells, index)
            result.readings.append(Reading(station_id, localise(naive, self.tz, fold), **values))
        return result

    def _values(self, cells: list[str], index: dict[str, int]) -> dict[str, float]:
        out: dict[str, float] = {}
        for column, target in self.COLUMN_MAP.items():
            idx = index.get(column)
            if idx is None:
                continue
            raw = cells[idx]
            if target == "wind_dir_deg":
                deg = compass_to_degrees(raw)
                if deg is None:
                    deg = parse_number(raw)
                if deg is not None:
                    out[target] = deg
                continue
            num = parse_number(raw)
            if num is None:
                continue
            if target in ("air_temp_c", "dew_point_c"):
                num = units.to_celsius(num, self.temp_unit)
            elif target == "wind_speed_mps":
                num = units.speed_to_mps(num, self.speed_unit)
            out[target] = num
        return out


def _stack(top: list[str], bottom: list[str]) -> list[str]:
    width = max(len(top), len(bottom))
    top = top + [""] * (width - len(top))
    bottom = bottom + [""] * (width - len(bottom))
    return [" ".join(p for p in (a, b) if p) for a, b in zip(top, bottom, strict=True)]


def _parse_when(date_text: str, time_text: str) -> datetime | None:
    day = None
    for fmt in ("%m/%d/%y", "%m/%d/%Y", "%d.%m.%y", "%Y-%m-%d"):
        try:
            day = datetime.strptime(date_text, fmt)
            break
        except ValueError:
            continue
    if day is None:
        return None
    m = _TIME_RE.match(time_text.strip())
    if m:
        hour, minute, half = int(m.group(1)), int(m.group(2)), m.group(3).lower()
        if hour == 12:
            hour = 0
        if half == "p":
            hour += 12
    else:
        try:
            t = datetime.strptime(time_text.strip(), "%H:%M")
        except ValueError:
            return None
        hour, minute = t.hour, t.minute
    if hour > 23 or minute > 59:
        return None
    return day.replace(hour=hour, minute=minute)
