import dataclasses

import pytest

from budline.config import parse_farm
from budline.config.farm_file import review
from budline.config.farm_file.checks import CHECKS, Severity

FIX_FARM = {"farm": {"name": "T", "lat": 46.0, "lon": -120.0}}


def farm(**extra):
    return parse_farm({**FIX_FARM, **extra})


def where(findings):
    return {f.where for f in findings}


def test_hillside_fixture_findings(hillside_farm):
    found = review(hillside_farm)
    assert all(f.severity in (Severity.WARN, Severity.NOTE) for f in found)
    assert "stations.hilltop" not in where(found)


def test_block_without_station_and_unused_station():
    f = farm(stations=[{"id": "s1"}], blocks=[{"id": "a", "name": "A", "crop": "apple", "area_ha": 2}])
    found = review(f)
    assert "blocks.a" in where(found)
    assert "stations.s1" in where(found)
    assert found[0].severity is Severity.WARN


def test_large_offsets():
    f = farm(stations=[{"id": "s"}], blocks=[{"id": "a", "name": "A", "crop": "apple", "area_ha": 2,
                                                  "cold_offset_c": -4.5, "stations": [{"id": "s", "offset_c": 3.5}]}])
    assert {"blocks.a.cold_offset_c", "blocks.a.stations.s"} <= where(review(f))


def test_thin_heaters_and_wind_coverage():
    f = farm(stations=[{"id": "s"}], blocks=[{
        "id": "a", "name": "A", "crop": "apple", "area_ha": 10, "stations": [{"id": "s"}],
        "heaters": [{"id": "h", "kind": "propane", "count": 50, "area_ha": 10}],
        "wind_machines": [{"id": "w"}],
    }])
    found = where(review(f))
    assert "blocks.a.heaters.h" in found
    assert "blocks.a.wind_machines" in found


def test_zone_without_source_only_matters_with_several_sources():
    zones = [{"id": "z", "area_ha": 1, "rate_mm_h": 3}]
    block = {"id": "a", "name": "A", "crop": "apple", "area_ha": 1, "sprinkler_zones": zones}
    one = farm(blocks=[block], water_sources=[{"id": "p", "pump_m3_h": 50}])
    assert "blocks.a.sprinkler_zones.z" not in where(review(one))
    two = farm(blocks=[block], water_sources=[{"id": "p", "pump_m3_h": 50}, {"id": "q", "pump_m3_h": 50}])
    assert "blocks.a.sprinkler_zones.z" in where(review(two))


def test_auto_control_needs_controllers(hillside_farm):
    auto = dataclasses.replace(hillside_farm, auto_control=True)
    assert not any("auto_control" in f.message for f in review(auto))
    stripped = dataclasses.replace(auto, controllers={})
    assert "blocks.b7.wm-3" in where(review(stripped))


def test_checks_registered():
    assert len(CHECKS) >= 7
    assert str(review(farm(stations=[{"id": "s"}]))[0]).startswith("note  stations.s")


def test_cli_farm_check(cli, tmp_path):
    from tests.cli_support import FIX

    out = cli("farm", "check", str(FIX / "farms" / "hillside.toml")).output
    assert "2 blocks, 2 stations" in out
    bad = tmp_path / "f.toml"
    bad.write_text('[farm]\nname = "X"\nlat = 46\nlon = -120\n[[blocks]]\nid = "a"\nname = "A"\ncrop = "apple"\n'
                   'area_ha = 2\n')
    assert cli("farm", "check", str(bad)).exit_code == 0
    assert cli("farm", "check", "--strict", str(bad), ok=False).exit_code == 1
    broken = tmp_path / "g.toml"
    broken.write_text('[farm]\nname = "X"\nlat = 146\nlon = -120\n')
    assert cli("farm", "check", str(broken), ok=False).exit_code == 2


@pytest.mark.parametrize("severity", list(Severity))
def test_severity_values(severity):
    assert severity.value in {"note", "warn"}


def test_repeated_block_names():
    blocks = [{"id": c, "name": "Lower Gala", "crop": "apple", "area_ha": 1} for c in ("a", "b")]
    assert "blocks.b.name" in where(review(farm(blocks=blocks)))


def test_station_far_from_block():
    f = farm(stations=[{"id": "s", "elevation_m": 400}],
             blocks=[{"id": "a", "name": "A", "crop": "apple", "area_ha": 1, "elevation_m": 250,
                      "stations": [{"id": "s"}]}])
    found = [x for x in review(f) if x.where == "blocks.a.stations.s"]
    assert found and "150 m" in found[0].message


def test_sync_prints_warnings(cli, tmp_path):
    p = tmp_path / "f.toml"
    p.write_text('[farm]\nname = "Y"\nlat = 46\nlon = -120\n[[blocks]]\nid = "a"\nname = "A"\ncrop = "apple"\n'
                 'area_ha = 2\n')
    out = cli("farm", "sync", str(p)).output
    assert "check warn  blocks.a" in out
