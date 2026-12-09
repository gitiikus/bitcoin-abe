from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect

from budline.db import Database
from budline.db.migrate import current, downgrade, head, pending, upgrade
from budline.db.models import Base


def fresh(tmp_path):
    return Database(f"sqlite:///{tmp_path / 'm.sqlite3'}")


def test_upgrade_to_head_creates_every_table(tmp_path):
    db = fresh(tmp_path)
    assert pending(db.engine)
    upgrade(db.engine)
    assert current(db.engine) == head()
    assert not pending(db.engine)
    tables = set(inspect(db.engine).get_table_names()) - {"alembic_version"}
    assert tables == set(Base.metadata.tables)


def test_migrations_match_models(tmp_path):
    db = fresh(tmp_path)
    upgrade(db.engine)
    with db.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diff == []


def test_downgrade_to_base_drops_everything(tmp_path):
    db = fresh(tmp_path)
    upgrade(db.engine)
    downgrade(db.engine, "base")
    assert set(inspect(db.engine).get_table_names()) <= {"alembic_version"}
    assert current(db.engine) is None


def test_migrated_schema_is_usable(tmp_path, hillside_farm):
    from budline.db import load_blocks, sync_farm

    db = fresh(tmp_path)
    upgrade(db.engine)
    with db.transaction() as s:
        farm_id = sync_farm(s, hillside_farm).farm_id
    with db.transaction() as s:
        assert set(load_blocks(s, farm_id)) == {"b7", "c2"}


def test_0007_backfills_existing_rows(tmp_path):
    from sqlalchemy import text

    db = fresh(tmp_path)
    upgrade(db.engine, "0006")
    with db.engine.begin() as conn:
        conn.execute(text("INSERT INTO farms (name, timezone, lat, lon, created_at) VALUES ('F','UTC',1,1,:t)"),
                     {"t": "2025-01-01 00:00:00"})
        conn.execute(text("INSERT INTO contacts (farm_id, name, tier, min_level, blocks, active) "
                          "VALUES (1, 'Ana', 1, 2, '[]', 1)"))
        conn.execute(text("INSERT INTO alerts (farm_id, subject, kind, level, peak_level, opened_at, updated_at, "
                          "tier_notified, summary) VALUES (1, 'block:a', 'frost', 2, 2, :t, :t, 1, 'x')"),
                     {"t": "2025-01-01 00:00:00"})
    upgrade(db.engine)
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT language, units FROM contacts")).one() == ("en", "C")
        assert conn.execute(text("SELECT facts FROM alerts")).scalar() == "{}"


def test_0009_backfills_delivery_farm_and_downgrades(tmp_path):
    from sqlalchemy import text

    db = fresh(tmp_path)
    upgrade(db.engine, "0008")
    with db.engine.begin() as conn:
        conn.execute(
            text("INSERT INTO farms (name, timezone, lat, lon, created_at) VALUES ('F','UTC',1,1,'2025-01-01')")
        )
        conn.execute(text("INSERT INTO alerts (farm_id, subject, kind, level, peak_level, opened_at, updated_at, "
                          "tier_notified, summary, facts) VALUES (1,'block:a','frost',2,2,'2025-01-01','2025-01-01',1,"
                          "'x','{}')"))
        conn.execute(text("INSERT INTO deliveries (alert_id, channel, address, body, status, attempts, "
                          "next_attempt_at, created_at) VALUES (1,'sms','+1','x','sent',1,'2025-01-01','2025-01-01')"))
    upgrade(db.engine)
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT farm_id, kind FROM deliveries")).one() == (1, "alert")
    with db.engine.begin() as conn:
        conn.execute(text("INSERT INTO deliveries (farm_id, kind, channel, address, body, status, attempts, "
                          "next_attempt_at, created_at) VALUES (1,'digest','email','a@x','x','sent',1,"
                          "'2025-01-01','2025-01-01')"))
    downgrade(db.engine, "0008")
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM deliveries")).scalar() == 1


def test_parent_table_rebuild_keeps_children(tmp_path):
    from sqlalchemy import text

    db = fresh(tmp_path)
    upgrade(db.engine, "0010")
    with db.engine.begin() as conn:
        conn.execute(
            text("INSERT INTO farms (name, timezone, lat, lon, created_at) VALUES ('F','UTC',1,1,'2025-01-01')")
        )
        conn.execute(text("INSERT INTO stations (farm_id, code, format, elevation_m, canopy_height_m, "
                          "upper_height_m, active) VALUES (1,'s','push',0,1.5,10,1)"))
    upgrade(db.engine)
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM stations")).scalar() == 1
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
