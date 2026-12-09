from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from budline.stations.fields import parse_number
from budline.stations.importers.base import (
    ColumnBinding,
    ImportResult,
    RowError,
    RowReader,
    bind_columns,
    localise,
    sniff_rows,
)


@dataclass
class MappedCsvImporter:
    """Plain CSV with one header row, columns bound by configuration."""

    timestamp_column: str
    bindings: Sequence[ColumnBinding]
    tz: ZoneInfo | None = None
    timestamp_format: str | None = None
    station_column: str | None = None
    name: str = "csv"

    def parse(self, text: str, station_id: str) -> ImportResult:
        result = ImportResult(source=self.name)
        rows = iter(sniff_rows(text))
        header = next(rows, None)
        if not header:
            result.errors.append(RowError(1, "empty file"))
            return result
        header = [h.strip() for h in header]
        if self.timestamp_column not in header:
            result.errors.append(RowError(1, f"timestamp column {self.timestamp_column!r} missing"))
            return result
        positions = bind_columns(header, self.bindings)
        missing = {b.column for b in self.bindings} - {b.column for b in positions.values()}
        if missing:
            result.meta["unbound_columns"] = ",".join(sorted(missing))
        ts_idx = header.index(self.timestamp_column)
        st_idx = header.index(self.station_column) if self.station_column in header else None

        RowReader(
            width=len(header),
            positions=positions,
            when=lambda row: self._timestamp(row[ts_idx]),
            describe_ts=lambda row: repr(row[ts_idx]),
            station_for=(lambda row: row[st_idx].strip() or None) if st_idx is not None else None,
        ).read(result, enumerate(rows, start=2), station_id)
        return result

    def _timestamp(self, raw: str) -> datetime | None:
        text = raw.strip()
        if not text:
            return None
        if self.timestamp_format == "epoch":
            num = parse_number(text)
            return datetime.fromtimestamp(num, UTC) if num is not None else None
        try:
            parsed = (
                datetime.strptime(text, self.timestamp_format)
                if self.timestamp_format
                else datetime.fromisoformat(text.replace("Z", "+00:00"))
            )
        except ValueError:
            return None
        if parsed.tzinfo is not None or self.tz is None:
            return parsed
        return localise(parsed, self.tz)
