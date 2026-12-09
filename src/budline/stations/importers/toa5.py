from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from budline.stations.fields import FIELDS, UnitError, normalise_unit, parse_number
from budline.stations.importers.base import (
    ColumnBinding,
    ImportResult,
    RowError,
    WallClock,
    bind_columns,
    collect_values,
    sniff_rows,
)
from budline.stations.readings import Reading

DEFAULT_COLUMNS: dict[str, str] = {
    "AirTC_Avg": "air_temp_c",
    "AirTC": "air_temp_c",
    "AirT_C_Avg": "air_temp_c",
    "RH": "rh_pct",
    "RH_Avg": "rh_pct",
    "DewPtC_Avg": "dew_point_c",
    "WS_ms_Avg": "wind_speed_mps",
    "WS_ms": "wind_speed_mps",
    "WindDir": "wind_dir_deg",
    "WindDir_D1_WVT": "wind_dir_deg",
    "BattV_Min": "battery_v",
    "BattV": "battery_v",
    "LWmV_Avg": "leaf_wetness",
}

_TS_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S.%f")


@dataclass
class Toa5Importer:
    tz: ZoneInfo
    columns: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_COLUMNS))
    upper_column: str | None = None
    name: str = "toa5"

    def __post_init__(self) -> None:
        if self.upper_column is not None:
            self.columns = {**self.columns, self.upper_column: "upper_temp_c"}

    @staticmethod
    def sniff(head: str) -> bool:
        first = head.splitlines()[0] if head else ""
        return first.startswith('"TOA5"') or first.startswith("TOA5,")

    def parse(self, text: str, station_id: str) -> ImportResult:
        result = ImportResult(source=self.name)
        rows = list(sniff_rows(text))
        if len(rows) < 4:
            result.errors.append(RowError(1, "TOA5 file needs four header lines"))
            return result
        env, header, unit_row, _proc = rows[:4]
        if not env or env[0].strip() != "TOA5":
            result.errors.append(RowError(1, f"not a TOA5 file (first field {env[:1]})"))
            return result
        result.meta = _environment(env)
        bindings = self._bindings(header, unit_row, result)
        if "TIMESTAMP" not in header:
            result.errors.append(RowError(2, "no TIMESTAMP column"))
            return result
        ts_idx = header.index("TIMESTAMP")
        rec_idx = header.index("RECORD") if "RECORD" in header else None
        positions = bind_columns(header, bindings)

        last_record: int | None = None
        clock = WallClock(self.tz)
        for offset, row in enumerate(rows[4:], start=5):
            if not row or all(not c.strip() for c in row):
                result.skipped += 1
                continue
            if len(row) != len(header):
                result.errors.append(RowError(offset, f"expected {len(header)} fields, got {len(row)}"))
                continue
            naive = _parse_ts(row[ts_idx])
            if naive is None:
                result.errors.append(RowError(offset, f"bad timestamp {row[ts_idx]!r}"))
                continue
            if rec_idx is not None:
                rec = parse_number(row[rec_idx])
                if rec is not None and last_record is not None and rec < last_record:
                    result.meta["record_reset_line"] = str(offset)
                last_record = int(rec) if rec is not None else last_record
            values = collect_values(row, positions)
            result.readings.append(Reading(station_id, clock.stamp(naive), **values))
        return result

    def _bindings(self, header: Sequence[str], unit_row: Sequence[str], result: ImportResult) -> list[ColumnBinding]:
        out = []
        for idx, col in enumerate(header):
            target = self.columns.get(col.strip())
            if target is None:
                continue
            raw_unit = unit_row[idx] if idx < len(unit_row) else None
            try:
                unit = normalise_unit(FIELDS[target].quantity, raw_unit)
            except UnitError:
                if target == "leaf_wetness":
                    unit = None
                else:
                    result.errors.append(RowError(3, f"column {col}: unknown unit {raw_unit!r}"))
                    continue
            out.append(ColumnBinding(col.strip(), target, unit))
        return out


def _environment(env: Sequence[str]) -> dict[str, str]:
    keys = ["format", "station_name", "logger_model", "serial", "os_version", "program", "signature", "table"]
    return {k: v.strip() for k, v in zip(keys, env, strict=False)}


def _parse_ts(raw: str) -> datetime | None:
    text = raw.strip().strip('"')
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None
