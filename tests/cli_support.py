from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from budline.cli import app
from budline.db import Database
from budline.db.migrate import upgrade

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def migrated_template(tmp_path_factory):
    path = tmp_path_factory.mktemp("template") / "template.sqlite3"
    template = Database(f"sqlite:///{path}")
    upgrade(template.engine)
    template.dispose()
    return path


@pytest.fixture
def cli(tmp_path, migrated_template):
    cfg = tmp_path / "budline.toml"
    dbfile = tmp_path / "farm.sqlite3"
    shutil.copy(migrated_template, dbfile)
    cfg.write_text(f'[budline]\nsecret_key = "{"k" * 32}"\n[budline.database]\nurl = "sqlite:///{dbfile}"\n')
    runner = CliRunner()

    def run(*args, ok=True):
        result = runner.invoke(app, ["--config", str(cfg), *args])
        if ok:
            assert result.exit_code == 0, result.output
        return result

    run("farm", "sync", str(FIX / "farms" / "hillside.toml"))
    run.db = Database(f"sqlite:///{dbfile}")
    return run
