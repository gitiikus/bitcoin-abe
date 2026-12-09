import math
from datetime import UTC, date, datetime, timedelta

import pytest

from budline.db import readings as repo
from budline.ingest import ingest_readings
from budline.offsets import MIN_PAIRS, Pair, pair_up, radiative, suggest
from budline.solar import Night
from budline.stations import Reading
from budline.stations.series import Series
from tests.api_support import NOW, auth


def night(day):
    sunset = datetime(2025, 4, day, 2, 45, tzinfo=UTC)
    return Night(date(2025, 4, day - 1), sunset, sunset + timedelta(hours=10, minutes=30))


def series(code, start, n, temp, wind=None, step=10):
    return Series(
        Reading(code, start + timedelta(minutes=step * i), air_temp_c=temp(i), wind_speed_mps=wind) for i in range(n)
    )


def cooling(i):
    return 8.0 - 2.5 * math.sqrt(i / 6)


def test_pair_up_matches_within_tolerance():
    t0 = night(10).sunset
    ref = series("ref", t0, 10, cooling)
    probe = series("p", t0 + timedelta(minutes=3), 10, lambda i: cooling(i) - 1.0)
    pairs = pair_up(ref, probe)
    assert len(pairs) == 10
    assert pairs[0].diff_c == pytest.approx(-1.0 + (cooling(0) - cooling(0)), abs=0.5)
    assert pair_up(ref, Series(), timedelta(minutes=1)) == []


def test_radiative_drops_windy_and_daytime():
    n = night(10)
    pairs = [
        Pair(n.sunset + timedelta(hours=1), 3.0, 2.0, 0.5),
        Pair(n.sunset + timedelta(hours=2), 2.0, 1.9, 4.0),
        Pair(n.sunrise + timedelta(hours=3), 9.0, 9.5, 0.2),
    ]
    grouped = radiative(pairs, [n])
    assert list(grouped) == ["2025-04-09"]
    assert len(grouped["2025-04-09"]) == 1


def test_suggest_needs_enough_pairs():
    n = night(10)
    few = {"x": [Pair(n.sunset, 1, 0, None)] * (MIN_PAIRS - 1)}
    assert suggest("p", "r", few) is None


def test_suggest_finds_colder_pocket():
    grouped = {}
    for day in (10, 11, 12):
        n = night(day)
        ref = series("ref", n.sunset, 60, cooling)
        probe = series("p", n.sunset, 60, lambda i: cooling(i) - 0.4 - 0.15 * (8 - cooling(i)))
        grouped.update(radiative(pair_up(ref, probe), [n]))
    s = suggest("p", "ref", grouped)
    assert s.nights == 3
    assert s.pairs == 180
    assert s.cold_hours_mean_c < s.mean_c < 0
    assert s.slope > 0
    assert s.confident
    assert s.suggested_c == round(s.cold_hours_mean_c, 1)


def test_offset_endpoint(env, farm_db):
    client, farm_id, p = env
    db, _ = farm_db
    with db.transaction() as s:
        for code, shift in (("nw-tower", 0.0), ("hilltop", -0.8)):
            st = repo.station_by_code(s, farm_id, code)
            for day in (9, 10, 11):
                n = night(day)
                rs = [
                    Reading(
                        code, n.sunset + timedelta(minutes=10 * i), air_temp_c=cooling(i) + shift, wind_speed_mps=0.4
                    )
                    for i in range(40)
                ]
                ingest_readings(s, st, rs, NOW)
    r = client.get(
        f"/farms/{farm_id}/offsets",
        params={"probe": "hilltop", "reference": "nw-tower", "days": 10},
        headers=auth(p["manager"]),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["suggested_c"] == pytest.approx(-0.8, abs=0.05)
    assert body["nights"] == 3
    assert (
        client.get(
            f"/farms/{farm_id}/offsets", params={"probe": "x", "reference": "nw-tower"}, headers=auth(p["manager"])
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/farms/{farm_id}/offsets",
            params={"probe": "hilltop", "reference": "nw-tower"},
            headers=auth(p["operator"]),
        ).status_code
        == 403
    )


def test_describe():
    from budline.offsets import OffsetSuggestion, describe

    text = describe(OffsetSuggestion("p", "r", 2, 80, -0.5, -0.9, 0.4, 0.1, False))
    assert "p runs 0.9C colder than r" in text
    assert "not enough calm nights" in text
    assert text.endswith("cold_offset_c = -0.9")
    assert "warmer" in describe(OffsetSuggestion("p", "r", 4, 80, 0.3, 0.4, 0.2, 0.0, True))


def test_cli_offset(cli):
    out = cli("offset", "1", "hilltop", "nw-tower", ok=False)
    assert out.exit_code == 1
    assert "not enough calm night" in out.output
    assert cli("offset", "1", "ghost", "nw-tower", ok=False).exit_code == 2


def _grouped(days, shift=-0.6, noise=0.0):
    grouped = {}
    for k, day in enumerate(days):
        n = night(day)
        ref = series("ref", n.sunset, 40, cooling)
        probe = series("p", n.sunset, 40, lambda i, k=k: cooling(i) + shift + (noise if (i + k) % 2 else -noise))
        grouped.update(radiative(pair_up(ref, probe), [n]))
    return grouped


def test_two_nights_are_not_confident():
    s = suggest("p", "ref", _grouped([10, 11]))
    assert s.nights == 2
    assert not s.confident


def test_noisy_probe_is_not_confident():
    s = suggest("p", "ref", _grouped([10, 11, 12, 13], noise=2.0))
    assert s.sd_c > 1.5
    assert not s.confident
    assert s.mean_c == pytest.approx(-0.6, abs=0.1)


def test_constant_offset_has_flat_slope():
    s = suggest("p", "ref", _grouped([10, 11, 12]))
    assert s.slope == pytest.approx(0.0, abs=1e-6)
    assert s.suggested_c == -0.6


def test_readings_without_wind_count_as_calm():
    n = night(10)
    grouped = radiative([Pair(n.sunset + timedelta(hours=1), 2.0, 1.0, None)], [n])
    assert len(grouped["2025-04-09"]) == 1


def test_probe_gaps_are_skipped():
    t0 = night(10).sunset
    ref = series("ref", t0, 6, cooling)
    probe = Series([Reading("p", t0, air_temp_c=None, rh_pct=80), Reading("p", t0 + timedelta(minutes=10),
                                                                            air_temp_c=5.0)])
    assert [p.probe_c for p in pair_up(ref, probe)] == [5.0]


def test_suggest_from_db_unknown_station(farm_db):
    from budline.db.models import FarmRow
    from budline.offsets import suggest_from_db

    db, farm_id = farm_db
    with db.transaction() as s:
        with pytest.raises(LookupError):
            suggest_from_db(s, s.get(FarmRow, farm_id), "ghost", "nw-tower", NOW)


def test_cold_hours_weighted_differently_from_mean():
    grouped = {}
    for day in (10, 11, 12):
        n = night(day)
        ref = series("ref", n.sunset, 40, cooling)
        probe = series("p", n.sunset, 40, lambda i: cooling(i) - (1.2 if cooling(i) < 2.0 else 0.2))
        grouped.update(radiative(pair_up(ref, probe), [n]))
    s = suggest("p", "ref", grouped)
    assert s.cold_hours_mean_c == pytest.approx(-1.2)
    assert s.mean_c > s.cold_hours_mean_c
