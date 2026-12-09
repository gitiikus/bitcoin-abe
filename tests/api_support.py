from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from budline.api.app import create_app
from budline.auth import tokens
from budline.config import Settings
from budline.db import readings as repo
from budline.db.models import FarmRow, MembershipRow, UserRow

NOW = datetime(2025, 4, 13, 10, 0, tzinfo=UTC)
SECRET = "s" * 32
HOOK_SECRET = "hook-secret"

PEOPLE = [
    ("owner@x", "owner", []),
    ("manager@x", "manager", []),
    ("op@x", "operator", ["b7"]),
    ("view@x", "viewer", ["c2"]),
]


def auth(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


class Caller:
    """Calls the test API as one of the fixture people: api.get("/farms", "viewer")."""

    def __init__(self, client: TestClient, people: dict) -> None:
        self.client = client
        self.people = people

    def _do(self, method: str, url: str, role: str | None, **kw):
        headers = kw.pop("headers", {})
        if role is not None:
            headers = {**headers, **auth(self.people[role])}
        return self.client.request(method, url, headers=headers, **kw)

    def get(self, url: str, role: str | None = None, **kw):
        return self._do("GET", url, role, **kw)

    def post(self, url: str, role: str | None = None, **kw):
        return self._do("POST", url, role, **kw)

    def put(self, url: str, role: str | None = None, **kw):
        return self._do("PUT", url, role, **kw)

    def delete(self, url: str, role: str | None = None, **kw):
        return self._do("DELETE", url, role, **kw)


@pytest.fixture
def api(env) -> Caller:
    client, _, people = env
    return Caller(client, people)


@pytest.fixture
def env(farm_db):
    """(client, farm_id, tokens) with one user per role plus a station token for nw-tower."""
    db, farm_id = farm_db
    settings = Settings(secret_key=SECRET, alerts={"inbound_secret": HOOK_SECRET})
    with db.transaction() as s:
        other = FarmRow(name="Elsewhere", lat=46, lon=-119)
        s.add(other)
        s.flush()
        people: dict = {}
        for email, role, blocks in PEOPLE:
            u = UserRow(email=email, name=email.split("@")[0])
            s.add(u)
            s.flush()
            s.add(MembershipRow(user_id=u.id, farm_id=farm_id, role=role, blocks=blocks))
            people[role] = tokens.issue(s, SECRET, "t", [], user_id=u.id).plaintext
        station = repo.station_by_code(s, farm_id, "nw-tower")
        people["station"] = tokens.issue(s, SECRET, "logger", [], station_id=station.id).plaintext
        people["other_farm"] = other.id
    client = TestClient(create_app(settings, db, clock=lambda: NOW))
    return client, farm_id, people
