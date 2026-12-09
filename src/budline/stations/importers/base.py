from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from budline.stations.fields import FIELDS, parse_number, to_canonical
from budline.stations.readings import Reading


@dataclass(frozen=True, slots=True)
class RowError:
    line: int
    message: str


@dataclass
class ImportResult:
    source: str
    readings: list[Reading] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    skipped: int = 0
    meta: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def span(self) -> tuple[datetime, datetime] | None:
        if not self.readings:
            return None
        stamps = [r.observed_at for r in self.readings]
        return min(stamps), max(stamps)


@dataclass(frozen=True, slots=True)
class ColumnBinding:
    column: str
    field: str
    unit: str | None = None

    def __post_init__(self) -> None:
        if self.field not in FIELDS:
            raise ValueError(f"cannot bind column {self.column!r} to unknown field {self.field!r}")

    def convert(self, value: float) -> float:
        return to_canonical(FIELDS[self.field].quantity, value, self.unit)


class Importer(Protocol):
    name: str

    def parse(self, text: str, station_id: str) -> ImportResult: ...


def read_text(source: str | Path | bytes) -> str:
    if isinstance(source, bytes):
        raw = source
    elif isinstance(source, Path) or (isinstance(source, str) and "\n" not in source and len(source) < 4096):
        path = Path(source)
        if path.exists():
            raw = path.read_bytes()
        else:
            return str(source)
    else:
        return source
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("could not decode logger file")


def sniff_rows(text: str) -> Iterator[list[str]]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
    except csv.Error:
        dialect = csv.excel
    yield from csv.reader(io.StringIO(text), dialect)


def localise(naive: datetime, tz: ZoneInfo, fold_hint: int = 0) -> datetime:
    """Attach a zone to a logger wall-clock time.

    Loggers keep local standard or daylight time without saying which, so the
    autumn repeat hour is ambiguous. fold_hint picks the side; importers pass 1
    once they have seen the clock jump backwards.
    """
    return naive.replace(tzinfo=tz, fold=fold_hint)


def bind_columns(header: Iterable[str], bindings: Iterable[ColumnBinding]) -> dict[int, ColumnBinding]:
    positions = {name.strip(): idx for idx, name in enumerate(header)}
    out: dict[int, ColumnBinding] = {}
    for b in bindings:
        idx = positions.get(b.column)
        if idx is not None:
            out[idx] = b
    return out


def collect_values(row: Sequence[str], positions: dict[int, ColumnBinding]) -> dict[str, float]:
    values: dict[str, float] = {}
    for idx, binding in positions.items():
        num = parse_number(row[idx])
        if num is not None:
            values[binding.field] = binding.convert(num)
    return values
