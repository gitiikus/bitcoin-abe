from pathlib import Path

import pytest

from budline.db import Database

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def db():
    database = Database("sqlite://")
    database.create_all()
    yield database
    database.dispose()


@pytest.fixture
def hillside_farm():
    from budline.config import load_farm

    return load_farm(FIXTURES / "farms" / "hillside.toml")


@pytest.fixture
def farm_db(db, hillside_farm):
    """Database with the hillside fixture farm synced in. Yields (db, farm_id)."""
    from budline.db import sync_farm

    with db.transaction() as s:
        farm_id = sync_farm(s, hillside_farm).farm_id
    return db, farm_id


pytest_plugins = ["tests.api_support", "tests.cli_support", "tests.http_stub"]
