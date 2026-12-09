from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from budline.stations.fields import FIELDS, Quantity, compass_to_degrees, parse_number
from budline.stations.importers.base import (
    ColumnBinding,
    ImportResult,
    RowError,
    WallClock,
    bind_columns,
    collect_values,
)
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
        "Leaf Wet 1": "leaf_wetness",
    }

    @staticmethod
    def sniff(head: str) -> bool:
        lines = head.splitlines()
        if len(lines) < 2 or "\t" not in lines[0]:
            return False
        stacked = _stack(lines[0].split("\t"), lines[1].split("\t"))
        return "Date" in stacked and "Time" in stacked and any(c.startswith("Temp") for c in stacked)

    def bindings(self) -> list[ColumnBinding]:
        unit_for = {Quantity.TEMPERATURE: self.temp_unit, Quantity.SPEED: self.speed_unit}
        return [
            ColumnBinding(col, target, unit_for.get(FIELDS[target].quantity))
            for col, target in self.COLUMN_MAP.items()
        ]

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
        positions = bind_columns(header, self.bindings())
        dir_idx = header.index("Wind Dir") if "Wind Dir" in header else None
        clock = WallClock(self.tz)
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
            values = collect_values(cells, positions)
            if dir_idx is not None:
                direction = compass_to_degrees(cells[dir_idx])
                if direction is None:
                    direction = parse_number(cells[dir_idx])
                if direction is not None:
                    values["wind_dir_deg"] = direction
            result.readings.append(Reading(station_id, clock.stamp(naive), **values))
        return result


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
