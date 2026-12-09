import math
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from budline import operations as ops
from budline.db.models import AssessmentRow
from budline.engine import EquipmentRules, RiskLevel
from budline.equipment.wind_machine import WindRules
from budline.replay import Run, RunComparison, replay_night, timeline_rows
from budline.solar import frost_night
from budline.stations import Reading
from tests.factories import scout_stage, store_readings

EVENING = date(2025, 4, 12)
LAT, LON = 47.42, -120.31


def cold_night(db, farm_id, depth=3.6):
    """Readings every 10 min from sunset to two hours after sunrise, cooling then warming."""
    n = frost_night(EVENING, LAT, LON)
    total = int((n.sunrise - n.sunset).total_seconds() // 600)
    rows = []
    for k in range(total + 12):
        if k <= total:
            t = 6.0 - depth * math.sqrt(k / 6)
        else:
            t = 6.0 - depth * math.sqrt(total / 6) + (k - total) * 0.6
        rows.append(Reading("nw-tower", n.sunset + timedelta(minutes=10 * k), air_temp_c=t, upper_temp_c=t + 2.8,
                            dew_point_c=min(t, -5.0), wind_speed_mps=0.4))
    store_readings(db, farm_id, rows, now=n.sunrise + timedelta(hours=3))
    scout_stage(db, "b7", "full_bloom", n.sunset - timedelta(days=1))
    return n


def test_replay_starts_and_stops_like_live(farm_db):
    db, farm_id = farm_db
    n = cold_night(db, farm_id)
    with db.transaction() as s:
        result = replay_night(s, farm_id, EVENING, blocks=["b7"])
        assert s.scalar(select(func.count()).select_from(AssessmentRow)) == 0
    rep = result.blocks["b7"]
    assert set(result.blocks) == {"b7"}
    assert rep.steps[0].at == n.sunset
    assert rep.peak >= RiskLevel.CRITICAL
    wm = [r for r in rep.runs if r.equipment == "wm-3"]
    assert wm and n.sunset < wm[0].started_at < n.sunrise
    assert wm[0].stopped_at is None or wm[0].stopped_at > n.sunrise
    assert all(st.at <= n.sunrise + timedelta(hours=1) for st in rep.steps)


def test_steps_only_see_their_past(farm_db):
    db, farm_id = farm_db
    n = cold_night(db, farm_id)
    with db.transaction() as s:
        early = replay_night(s, farm_id, EVENING, blocks=["b7"]).blocks["b7"].steps[0]
    assert early.canopy_c == pytest.approx(6.0 - 0.6, abs=0.01)
    assert early.at == n.sunset


def test_compare_with_crew_runs(farm_db):
    db, farm_id = farm_db
    n = cold_night(db, farm_id)
    with db.transaction() as s:
        ref = ops.EquipmentRef(farm_id, "b7", "wm-3")
        ops.start_run(s, ref, n.sunrise - timedelta(hours=2), "ana")
        ops.stop_run(s, ref, n.sunrise + timedelta(minutes=30), "ana")
        result = replay_night(s, farm_id, EVENING, blocks=["b7"])
    cmp = {c.equipment: c for c in result.blocks["b7"].comparisons}
    assert cmp["wm-3"].actual_hours == pytest.approx(2.5)
    assert cmp["wm-3"].start_gap_min > 15
    assert "later than the engine" in cmp["wm-3"].verdict


def test_what_if_wider_wind_margin_starts_sooner(farm_db):
    db, farm_id = farm_db
    cold_night(db, farm_id)
    with db.transaction() as s:
        base = replay_night(s, farm_id, EVENING, blocks=["b7"])
        eager = replay_night(s, farm_id, EVENING, blocks=["b7"],
                             rules=EquipmentRules(wind=WindRules(start_margin_c=3.0)))
    def start(r):
        return min(x.started_at for x in r.blocks["b7"].runs if x.equipment == "wm-3")

    assert start(eager) < start(base)


def test_quiet_night_and_bad_input(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        result = replay_night(s, farm_id, EVENING, step=timedelta(minutes=30))
        assert all(r.runs == [] and r.peak is RiskLevel.CLEAR for r in result.blocks.values())
        with pytest.raises(LookupError):
            replay_night(s, farm_id, EVENING, blocks=["zz"])
        with pytest.raises(LookupError):
            replay_night(s, 999, EVENING)
        with pytest.raises(ValueError):
            replay_night(s, farm_id, EVENING, step=timedelta(seconds=30))


@pytest.mark.parametrize(
    ("engine", "actual", "fragment"),
    [
        (None, None, "not needed"),
        (None, 0, "run by hand"),
        (0, None, "nobody did"),
        (0, 10, "about when"),
        (60, 0, "60 min earlier"),
    ],
)
def test_comparison_verdicts(engine, actual, fragment):
    n = frost_night(EVENING, LAT, LON)
    at = lambda m: None if m is None else n.sunset + timedelta(minutes=m)  # noqa: E731
    assert fragment in RunComparison("wm", at(engine), at(actual), 1.0, 1.0).verdict


def test_run_hours_and_timeline_rows():
    n = frost_night(EVENING, LAT, LON)
    assert Run("wm", n.sunset, None).hours(n.sunset + timedelta(hours=2)) == 2.0
    from budline.replay import BlockReplay, Step

    steps = [Step(n.sunset + timedelta(minutes=10 * i), 1.0, RiskLevel.CLEAR if i < 3 else RiskLevel.WATCH,
                  ("wm",) if i == 4 else (), (), ()) for i in range(8)]
    rows = timeline_rows(BlockReplay("b7", steps), every=6)
    assert [s.at.minute for s in rows][:3] == [steps[0].at.minute, steps[3].at.minute, steps[4].at.minute]


def test_replay_api_and_cli(env, api, farm_db, cli):
    db, farm_id = farm_db
    cold_night(db, farm_id)
    url = f"/farms/{farm_id}/replay"
    r = api.get(url, "manager", params={"night": EVENING.isoformat(), "block": ["b7"], "step": 20})
    assert r.status_code == 200
    body = r.json()
    assert body["step_min"] == 20
    assert body["blocks"]["b7"]["peak"] in {"critical", "damage_likely"}
    assert body["blocks"]["b7"]["comparison"][0]["equipment"] == "wm-3"
    assert api.get(url, "operator", params={"night": EVENING.isoformat()}).status_code == 403
    assert api.get(url, "manager", params={"night": EVENING.isoformat(), "block": ["zz"]}).status_code == 404
    what_if = api.get(url, "manager", params={"night": EVENING.isoformat(), "block": ["b7"], "wind_start_margin": 2})
    assert what_if.status_code == 200
    out = cli("replay", "1", EVENING.isoformat(), "--block", "b7", "--step", "30").output
    assert "night of 2025-04-12" in out
    assert "wm-3: engine" in out
    assert cli("replay", "1", "yesterday", ok=False).exit_code != 0
