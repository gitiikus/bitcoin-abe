from __future__ import annotations

from zoneinfo import ZoneInfo

from budline.stations.importers.base import ColumnBinding, Importer, ImportResult, RowError, read_text
from budline.stations.importers.mapped_csv import MappedCsvImporter
from budline.stations.importers.toa5 import Toa5Importer
from budline.stations.importers.weatherlink import WeatherLinkImporter


def detect(text: str, tz: ZoneInfo) -> Importer | None:
    head = text.lstrip("﻿")[:200]
    if head.startswith('"TOA5"') or head.startswith("TOA5,"):
        return Toa5Importer(tz)
    first = head.splitlines()[0] if head else ""
    if "Temp" in first and "\t" in first:
        return WeatherLinkImporter(tz)
    return None


__all__ = [
    "ColumnBinding",
    "ImportResult",
    "Importer",
    "MappedCsvImporter",
    "RowError",
    "Toa5Importer",
    "WeatherLinkImporter",
    "detect",
    "read_text",
]
