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
    RowReader,
    WallClock,
    bind_columns,
)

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
        if len(lines) < 2:
            return False
        _, stacked = _header(lines)
        return "Date" in stacked and "Time" in stacked and any(c.startswith("Temp") for c in stacked)

    def bindings(self) -> list[ColumnBinding]:
        unit_for = {Quantity.TEMPERATURE: self.temp_unit, Quantity.SPEED: self.speed_unit}
        return [
            ColumnBinding(col, target, unit_for.get(FIELDS[target].quantity))
            for col, target in self.COLUMN_MAP.items()
        ]

    def parse(self, text: str, station_id: str) -> ImportResult:
        result = ImportResult(source=self.name)
        lines = text.splitlines()
        if len(lines) < 3:
            result.errors.append(RowError(1, "WeatherLink export needs two header lines"))
            return result
        delim, header = _header(lines)
        try:
            date_idx = header.index("Date")
            time_idx = header.index("Time")
        except ValueError:
            result.errors.append(RowError(1, "missing Date or Time column"))
            return result
        positions = bind_columns(header, self.bindings())
        dir_idx = header.index("Wind Dir") if "Wind Dir" in header else None

        def direction(cells) -> dict[str, float]:
            if dir_idx is None:
                return {}
            deg = compass_to_degrees(cells[dir_idx])
            if deg is None:
                deg = parse_number(cells[dir_idx])
            return {} if deg is None else {"wind_dir_deg": deg}

        rows = ((n, [c.strip() for c in line.split(delim)]) for n, line in enumerate(lines[2:], start=3))
        RowReader(
            width=len(header),
            positions=positions,
            when=lambda cells: _parse_when(cells[date_idx], cells[time_idx]),
            describe_ts=lambda cells: f"{cells[date_idx]} {cells[time_idx]}",
            clock=WallClock(self.tz),
            extra=direction,
        ).read(result, rows, station_id)
        return result


def _header(lines: list[str]) -> tuple[str, list[str]]:
    delim = "\t" if "\t" in lines[0] else ","
    top = [c.strip() for c in lines[0].split(delim)]
    bottom = [c.strip() for c in lines[1].split(delim)]
    return delim, _stack(top, bottom)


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
