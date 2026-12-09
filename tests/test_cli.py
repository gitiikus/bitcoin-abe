import shutil
from pathlib import Path

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from budline.cli import app
from budline.db import Database
from budline.db.migrate import upgrade
from budline.db.models import EquipmentRow, MembershipRow, ReadingRow, UserRow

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


def test_db_status(cli):
    assert "head 0012" in cli("db", "status").output
    assert "database at 0012" in cli("db", "upgrade").output


def test_farm_sync_and_list(cli):
    out = cli("farm", "list").output
    assert "Hillside Orchards" in out
    again = cli("farm", "sync", str(FIX / "farms" / "hillside.toml")).output
    assert "nothing to change" in again


def test_farm_sync_dry_run(cli, tmp_path):
    changed = tmp_path / "f.toml"
    changed.write_text((FIX / "farms" / "hillside.toml").read_text().replace("rate_mm_h = 3.2", "rate_mm_h = 3.6"))
    out = cli("farm", "sync", "--dry-run", str(changed)).output
    assert "updated   equipment:z7a" in out
    assert "dry run" in out
    with cli.db.transaction() as s:
        assert s.scalar(select(EquipmentRow).where(EquipmentRow.code == "z7a")).spec["rate_mm_h"] == 3.2


def test_farm_sync_reports_problems(cli, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text('[farm]\nname = "X"\nlat = 99\nlon = 0\n')
    result = cli("farm", "sync", str(bad), ok=False)
    assert result.exit_code == 2
    assert "farm.lat" in result.output


def test_import_logger_file(cli):
    out = cli("import", "Hillside Orchards", "nw-tower", str(FIX / "loggers" / "orchard_tower_toa5.dat")).output
    assert "5 stored" in out
    out = cli("import", "1", "nw-tower", str(FIX / "loggers" / "orchard_tower_toa5.dat")).output
    assert "5 already had" in out
    with cli.db.transaction() as s:
        assert len(s.scalars(select(ReadingRow)).all()) == 5


def test_import_unknown_station(cli):
    result = cli("import", "1", "ghost", str(FIX / "loggers" / "orchard_tower_toa5.dat"), ok=False)
    assert result.exit_code != 0


def test_users_grants_and_tokens(cli):
    cli("user", "add", "ana@example.org", "--name", "Ana", "--password", "long enough pass")
    assert cli("user", "add", "ana@example.org", "--name", "Ana", ok=False).exit_code != 0
    out = cli("user", "grant", "ana@example.org", "Hillside Orchards", "operator", "--block", "b7").output
    assert "operator on Hillside Orchards (b7)" in out
    cli("user", "grant", "ana@example.org", "1", "manager")
    with cli.db.transaction() as s:
        m = s.scalar(select(MembershipRow))
        assert (m.role, m.blocks) == ("manager", [])
        assert s.scalar(select(UserRow.password_hash)).startswith("scrypt$")
    tok = cli("token", "issue", "laptop", "--user", "ana@example.org", "--scope", "view").output
    assert tok.startswith("bdl_")
    st = cli("token", "issue", "logger", "--farm", "1", "--station", "nw-tower").output
    assert st.startswith("bdl_")


@pytest.mark.parametrize(
    "args",
    [
        ("user", "grant", "nobody@x", "1", "viewer"),
        ("token", "issue", "x"),
        ("token", "issue", "x", "--station", "nw-tower"),
        ("user", "grant", "ana@example.org", "1", "intern"),
    ],
)
def test_cli_rejects_bad_input(cli, args):
    cli("user", "add", "ana@example.org", "--name", "Ana")
    assert cli(*args, ok=False).exit_code != 0


def test_evaluate_and_worker_once(cli):
    cli("import", "1", "nw-tower", str(FIX / "loggers" / "orchard_tower_toa5.dat"))
    out = cli("evaluate", "Hillside Orchards").output
    assert "b7" in out and "c2" in out
    sched = cli("scheduler", "--once").output
    assert "queued" in sched
    assert "ran" in cli("worker", "--once").output


def test_jobs_status(cli):
    cli("scheduler", "--once")
    out = cli("jobs").output
    assert "queued" in out
    assert "oldest waiting:" in out


def test_prod_config_problems_stop_the_cli(tmp_path):
    cfg = tmp_path / "prod.toml"
    cfg.write_text('[budline]\nenvironment = "prod"\n')
    result = CliRunner().invoke(app, ["--config", str(cfg), "farm", "list"])
    assert result.exit_code == 3
    assert "secret_key" in result.output


def test_report_commands(cli):
    out = cli("report", "events", "1", "--from", "2025-04-01", "--to", "2025-04-20").output
    assert out.startswith("block,started")
    eq = cli("report", "equipment", "Hillside Orchards").output
    assert eq.startswith("block,equipment")


def test_cli_respects_last_owner(cli):
    cli("user", "add", "ana@example.org", "--name", "Ana")
    cli("user", "grant", "ana@example.org", "1", "owner")
    result = cli("user", "grant", "ana@example.org", "1", "viewer", ok=False)
    assert result.exit_code != 0
    assert "at least one owner" in result.output
    cli("user", "add", "ben@example.org", "--name", "Ben")
    cli("user", "grant", "ben@example.org", "1", "owner")
    assert "removed" in cli("user", "revoke", "ana@example.org", "1").output
    assert cli("user", "revoke", "ana@example.org", "1", ok=False).exit_code != 0
