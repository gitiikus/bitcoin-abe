from __future__ import annotations

from zoneinfo import ZoneInfo

from budline.stations.importers.base import ColumnBinding, Importer, ImportResult, RowError, decode, read_file
from budline.stations.importers.mapped_csv import MappedCsvImporter
from budline.stations.importers.toa5 import Toa5Importer
from budline.stations.importers.weatherlink import WeatherLinkImporter

SNIFFERS: list[type] = [Toa5Importer, WeatherLinkImporter]


def importer_for(fmt: str, tz: ZoneInfo, upper_column: str | None = None, text: str | None = None):
    """The importer a station's configured format calls for, sniffing the text when the format says push."""
    if fmt == "toa5":
        return Toa5Importer(tz, upper_column=upper_column)
    if fmt == "weatherlink":
        return WeatherLinkImporter(tz)
    if text is not None:
        return detect(text, tz)
    return None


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
    "importer_for",
    "read_file",
]
