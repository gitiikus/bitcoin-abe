from __future__ import annotations

from urllib.parse import urlparse

from budline.forecast.providers.base import ForecastError, HourlyPoint, Provider, fetch_json
from budline.forecast.providers.nws import NwsGridpoint, expand_valid_times, parse_duration
from budline.forecast.providers.open_meteo import OpenMeteo

PROVIDERS: tuple[Provider, ...] = (NwsGridpoint(), OpenMeteo())


def by_name(name: str) -> Provider:
    for p in PROVIDERS:
        if p.name == name:
            return p
    raise ForecastError(f"unknown forecast provider {name!r}")


def for_url(url: str, doc: dict | None = None) -> Provider:
    """Pick the provider from the URL's host; anything else (file:// for one) is recognised by its shape."""
    host = urlparse(url).hostname or ""
    for p in PROVIDERS:
        if any(host == h or host.endswith("." + h) for h in p.hosts):
            return p
    if doc is not None:
        for p in PROVIDERS:
            if p.looks_like(doc):
                return p
    raise ForecastError(f"no forecast provider recognises {url}")


def fetch(url: str) -> tuple[Provider, list[HourlyPoint]]:
    doc = fetch_json(url)
    provider = for_url(url, doc)
    return provider, provider.parse(doc)


def parse_nws_gridpoint(doc: dict) -> list[HourlyPoint]:
    return NwsGridpoint().parse(doc)


__all__ = [
    "PROVIDERS",
    "ForecastError",
    "HourlyPoint",
    "NwsGridpoint",
    "OpenMeteo",
    "Provider",
    "by_name",
    "expand_valid_times",
    "fetch",
    "fetch_json",
    "for_url",
    "parse_duration",
    "parse_nws_gridpoint",
]
