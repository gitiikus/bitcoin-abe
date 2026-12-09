from __future__ import annotations

from zoneinfo import ZoneInfo

from budline.stations.importers.base import ColumnBinding, Importer, ImportResult, RowError, decode, read_file
from budline.stations.importers.mapped_csv import MappedCsvImporter
from budline.stations.importers.toa5 import Toa5Importer
from budline.stations.importers.weatherlink import WeatherLinkImporter

SNIFFERS: list[type] = [Toa5Importer, WeatherLinkImporter]


def detect(text: str, tz: ZoneInfo) -> Importer | None:
    head = text.lstrip("\ufeff")[:2048]
    for cls in SNIFFERS:
        if cls.sniff(head):
            return cls(tz)
    return None


__all__ = [
    "ColumnBinding",
    "ImportResult",
    "Importer",
    "MappedCsvImporter",
    "RowError",
    "Toa5Importer",
    "WeatherLinkImporter",
    "decode",
    "detect",
    "read_file",
]
