from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Protocol


class ForecastError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class HourlyPoint:
    at: datetime
    temp_c: float | None = None
    dew_point_c: float | None = None
    wind_mps: float | None = None
    sky_pct: float | None = None

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "at": self.at.isoformat()}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> HourlyPoint:
        return cls(**{**data, "at": datetime.fromisoformat(data["at"])})


class Provider(Protocol):
    name: str
    hosts: tuple[str, ...]

    def looks_like(self, doc: dict) -> bool: ...

    def parse(self, doc: dict) -> list[HourlyPoint]: ...


def fetch_json(url: str, timeout: float = 15.0, user_agent: str = "budline frost tooling") -> dict:
    headers = {"Accept": "application/geo+json, application/json", "User-Agent": user_agent}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise ForecastError(f"forecast service said {exc.code}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ForecastError(f"forecast service unreachable: {exc}") from None
    except ValueError:
        raise ForecastError("forecast service sent something that is not JSON") from None
