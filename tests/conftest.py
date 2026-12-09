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
