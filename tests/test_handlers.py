import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from budline.db import readings as repo
from budline.db.models import AssessmentRow, BlockRow, EquipmentRow, EquipmentRunRow, JobRow, StageObservationRow
from budline.engine import RiskLevel
from budline.evaluation import current_stage, evaluate_farm, running_equipment
from budline.ingest import ingest_readings
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import EVALUATE_FARM, INGEST_FILE, build_registry
from budline.phenology import DEFAULT_TABLES
from budline.stations import Reading
from tests.factories import make_block

LOGGERS = Path(__file__).parent / "fixtures" / "loggers"
NOW = datetime(2025, 4, 13, 10, 0, tzinfo=UTC)


@pytest.fixture
def farm_id(farm_db):
    return farm_db[1]


def seed_cold_night(db, farm_id, temps=(1.0, 0.2, -0.6, -1.4, -2.0)):
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        rs = [
            Reading("nw-tower", NOW - timedelta(minutes=10 * (len(temps) - 1 - i)), air_temp_c=t,
                    upper_temp_c=t + 2.5, rh_pct=85)
            for i, t in enumerate(temps)
        ]
        ingest_readings(s, st, rs, NOW)


def observe(db, code, stage, progress=0.0):
    with db.transaction() as s:
        pk = s.scalar(select(BlockRow.id).where(BlockRow.code == code))
        s.add(StageObservationRow(block_id=pk, stage=stage, progress=progress, observed_at=NOW - timedelta(days=1)))


def test_current_stage_defaults_to_first(db, farm_id):
    with db.transaction() as s:
        pk = s.scalar(select(BlockRow.id).where(BlockRow.code == "b7"))
        st = current_stage(s, pk, make_block(), DEFAULT_TABLES)
        assert (st.stage, st.source) == ("silver_tip", "default")


def test_evaluate_farm_stores_assessments(db, farm_id):
    seed_cold_night(db, farm_id)
    observe(db, "b7", "full_bloom")
    with db.transaction() as s:
        results = evaluate_farm(s, farm_id, NOW)
        levels = {a.block_id: a.level for a, _ in results}
        assert levels["b7"] >= RiskLevel.CRITICAL
        rows = s.scalars(select(AssessmentRow)).all()
        assert len(rows) == 2
        b7 = next(r for r, (a, _) in zip(rows, results, strict=True) if a.block_id == "b7")
        assert b7.payload["stage"] == "full_bloom"
        assert b7.payload["decisions"]["wm-3"]["verdict"] == "start"
        assert b7.canopy_temp_c == pytest.approx(-2.6)


def test_evaluate_farm_counts_open_runs(db, farm_id):
    seed_cold_night(db, farm_id)
    observe(db, "b7", "full_bloom")
    with db.transaction() as s:
        eq = s.scalar(select(EquipmentRow).where(EquipmentRow.code == "wm-3"))
        s.add(EquipmentRunRow(equipment=eq, started_at=NOW - timedelta(hours=1)))
    with db.transaction() as s:
        pk = s.scalar(select(BlockRow.id).where(BlockRow.code == "b7"))
        assert running_equipment(s, pk) == {"wm-3": NOW - timedelta(hours=1)}
        results = dict((a.block_id, a) for a, _ in evaluate_farm(s, farm_id, NOW))
        assert results["b7"].decisions["wm-3"].verdict.value == "keep_running"


def test_evaluate_missing_farm(db):
    with db.transaction() as s:
        with pytest.raises(LookupError):
            evaluate_farm(s, 42, NOW)


def test_ingest_job_then_evaluate_job(db, farm_id, tmp_path):
    src = tmp_path / "tower.dat"
    shutil.copy(LOGGERS / "orchard_tower_toa5.dat", src)
    with db.transaction() as s:
        enqueue(s, INGEST_FILE, {"farm_id": farm_id, "station": "nw-tower", "path": str(src)}, now=NOW)
    w = Worker(db, build_registry(), clock=lambda: NOW)
    assert w.drain() == 2
    with db.transaction() as s:
        jobs = {j.kind: j for j in s.scalars(select(JobRow))}
        assert jobs[INGEST_FILE].result["stored"] == 5
        assert jobs[EVALUATE_FARM].status == "done"
        assert jobs[EVALUATE_FARM].result["blocks"] == 2


@pytest.mark.parametrize(
    "payload",
    [{"farm_id": 99}, {"farm_id": None}, {"station": "ghost"}, {"station": "nw-tower", "path": "/nope/x.dat"}],
)
def test_bad_ingest_payloads_die_immediately(db, farm_id, payload):
    full = {"farm_id": farm_id, **payload}
    with db.transaction() as s:
        enqueue(s, INGEST_FILE, full, now=NOW)
    Worker(db, build_registry(), clock=lambda: NOW).run_once()
    with db.transaction() as s:
        assert s.scalar(select(JobRow.status)) == "dead"


def test_sprinklers_stop_on_daytime_evaluation(db, farm_id):
    observe(db, "b7", "full_bloom")
    midday = datetime(2025, 4, 13, 20, 0, tzinfo=UTC)
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        ingest_readings(s, st, [Reading("nw-tower", midday, air_temp_c=9.0, rh_pct=40)], midday)
        eq = s.scalar(select(EquipmentRow).where(EquipmentRow.code == "z7a"))
        s.add(EquipmentRunRow(equipment=eq, started_at=midday - timedelta(hours=12)))
    with db.transaction() as s:
        results = {a.block_id: a for a, _ in evaluate_farm(s, farm_id, midday)}
        assert results["b7"].decisions["z7a"].verdict.value == "stop"
        assert results["b7"].projected_min_c is None


def test_worker_settings_reach_handlers(db, farm_id):
    from budline.config import Settings

    seed_cold_night(db, farm_id)
    later = NOW + timedelta(minutes=45)
    with db.transaction() as s:
        enqueue(s, EVALUATE_FARM, {"farm_id": farm_id}, now=later)
    lax = Settings(stale_station_minutes=60, display_units="F")
    Worker(db, build_registry(), clock=lambda: later, settings=lax).drain()
    with db.transaction() as s:
        rows = s.scalars(select(AssessmentRow)).all()
        assert any(r.canopy_temp_c is not None for r in rows)


def test_default_settings_treat_old_readings_as_stale(db, farm_id):
    seed_cold_night(db, farm_id)
    later = NOW + timedelta(minutes=45)
    with db.transaction() as s:
        enqueue(s, EVALUATE_FARM, {"farm_id": farm_id}, now=later)
    Worker(db, build_registry(), clock=lambda: later).drain()
    with db.transaction() as s:
        assert all(r.canopy_temp_c is None for r in s.scalars(select(AssessmentRow)))
