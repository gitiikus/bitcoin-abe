import math

import pytest
from pydantic import ValidationError

from budline.config import FarmFileError, load_farm, load_settings, parse_farm
from budline.config.settings import Settings
from budline.equipment.base import PowerSource


def base_farm(**extra):
    data = {"farm": {"name": "T", "lat": 46.0, "lon": -120.0}}
    data.update(extra)
    return data


def test_settings_defaults(monkeypatch):
    monkeypatch.delenv("BUDLINE_ENVIRONMENT", raising=False)
    s = Settings()
    assert s.environment == "dev"
    assert s.database.url.startswith("sqlite")
    assert s.worker.max_attempts == 5


def test_settings_env_nested(monkeypatch):
    monkeypatch.setenv("BUDLINE_WORKER__MAX_ATTEMPTS", "9")
    monkeypatch.setenv("BUDLINE_TIMEZONE", "America/Los_Angeles")
    s = Settings()
    assert s.worker.max_attempts == 9
    assert s.timezone == "America/Los_Angeles"


def test_settings_reject_bad_values():
    with pytest.raises(ValidationError):
        Settings(timezone="Mars/Olympus")
    with pytest.raises(ValidationError):
        Settings(alerts={"quiet_start": "22:00"})
    with pytest.raises(ValidationError):
        Settings(alerts={"quiet_start": "22:00", "quiet_end": "22:00"})
    with pytest.raises(ValidationError):
        Settings(alerts={"quiet_start": "25:00", "quiet_end": "05:00"})


def test_load_settings_layers(tmp_path, monkeypatch):
    cfg = tmp_path / "budline.toml"
    cfg.write_text(
        '[budline]\nenvironment = "test"\ntimezone = "Europe/Berlin"\n'
        '[budline.database]\nurl = "sqlite:///file.db"\necho = true\n'
    )
    monkeypatch.setenv("BUDLINE_DATABASE__ECHO", "false")
    s = load_settings(cfg, display_units="F")
    assert s.environment == "test"
    assert s.timezone == "Europe/Berlin"
    assert s.database.url == "sqlite:///file.db"
    assert s.database.echo is False
    assert s.display_units == "F"


def test_production_checks():
    assert Settings(environment="dev").check_production() == []
    probs = Settings(environment="prod").check_production()
    assert any("secret_key" in p for p in probs)
    ok = Settings(environment="prod", secret_key="x" * 32, database={"url": "postgresql://x/y"})
    assert ok.check_production() == []


def test_load_farm_fixture(hillside_farm):
    farm = hillside_farm
    assert farm.name == "Hillside Orchards"
    assert str(farm.tz) == "America/Los_Angeles"
    b7 = farm.blocks["b7"]
    assert b7.cold_offset_c == -0.6
    assert b7.lat == 47.42
    assert b7.wind_machines[0].power is PowerSource.ELECTRIC
    assert b7.sprinkler_zones[0].flow_m3_h == pytest.approx(64)
    assert "low-spot" in b7.tags
    c2 = farm.blocks["c2"]
    assert c2.lat == 47.44
    assert c2.stations[0].weight == 2
    assert c2.heaters[0].burn_limit.total_seconds() == 8 * 3600
    assert farm.water["upper-pond"].stored_m3 == 4800
    assert farm.supply_of == {"z7a": "upper-pond", "c2-stacks": "shop-diesel"}


def test_unlimited_water_when_storage_missing():
    farm = parse_farm(base_farm(water_sources=[{"id": "well", "pump_m3_h": 50}]))
    assert math.isinf(farm.water["well"].stored_m3)


@pytest.mark.parametrize(
    ("data", "fragment"),
    [
        (base_farm(blocks=[{"id": "a", "name": "A", "crop": "apple", "area_ha": 0}]), "blocks[0].area_ha"),
        (base_farm(blocks=[{"id": "a", "name": "A", "crop": "apple", "area_ha": 1, "colour": "red"}]),
         "blocks[0].colour"),
        (base_farm(stations=[{"id": "s"}, {"id": "s"}]), "duplicate station id"),
        (base_farm(blocks=[{"id": "a", "name": "A", "crop": "apple", "area_ha": 1, "stations": [{"id": "x"}]}]),
         "unknown station"),
        (base_farm(blocks=[{"id": "a", "name": "A", "crop": "kiwi", "area_ha": 1}]), "blocks[0].crop"),
        ({"farm": {"name": "T", "lat": 46, "lon": -120, "timezone": "Nowhere/Land"}}, "farm.timezone"),
        ({"farm": {"name": "T", "lat": 146, "lon": -120}}, "farm.lat"),
    ],
)
def test_farm_errors_point_at_the_problem(data, fragment):
    with pytest.raises(FarmFileError) as exc:
        parse_farm(data)
    assert any(fragment in p for p in exc.value.problems), exc.value.problems


def test_duplicate_equipment_across_blocks():
    blocks = [
        {"id": "a", "name": "A", "crop": "apple", "area_ha": 1, "wind_machines": [{"id": "wm"}]},
        {"id": "b", "name": "B", "crop": "pear", "area_ha": 1, "heaters": [
            {"id": "wm", "kind": "propane", "count": 10, "area_ha": 1}]},
    ]
    with pytest.raises(FarmFileError, match="duplicate equipment"):
        parse_farm(base_farm(blocks=blocks))


def test_zone_with_unknown_source():
    blocks = [{"id": "a", "name": "A", "crop": "apple", "area_ha": 1,
               "sprinkler_zones": [{"id": "z", "area_ha": 1, "rate_mm_h": 3, "source": "lake"}]}]
    with pytest.raises(FarmFileError, match="unknown water source"):
        parse_farm(base_farm(blocks=blocks))


def test_broken_toml(tmp_path):
    p = tmp_path / "bad.toml"
    p.write_text("[farm\nname=")
    with pytest.raises(FarmFileError, match="bad.toml"):
        load_farm(p)


def test_station_entries_build_importers(hillside_farm):
    from budline.stations.importers import Toa5Importer, WeatherLinkImporter, importer_for

    farm = hillside_farm

    def imp(entry):
        return importer_for(entry.format, farm.tz, entry.upper_column)

    toa = imp(farm.stations["nw-tower"])
    assert isinstance(toa, Toa5Importer)
    assert toa.columns["AirTC_10m_Avg"] == "upper_temp_c"
    assert isinstance(imp(farm.stations["hilltop"]), WeatherLinkImporter)
    pushed = parse_farm(base_farm(stations=[{"id": "p"}]))
    assert imp(pushed.stations["p"]) is None


def test_imperial_inputs_convert():
    blocks = [{"id": "a", "name": "A", "crop": "apple", "area_ac": 10,
               "sprinkler_zones": [{"id": "z", "area_ac": 5, "rate_gpm_per_acre": 50}]}]
    farm = parse_farm(base_farm(blocks=blocks))
    b = farm.blocks["a"]
    assert b.area_ha == pytest.approx(4.0469, abs=1e-3)
    z = b.sprinkler_zones[0]
    assert z.area_ha == pytest.approx(2.0234, abs=1e-3)
    assert z.rate_mm_h == pytest.approx(2.806, abs=1e-3)


def test_metric_and_imperial_together_rejected():
    blocks = [{"id": "a", "name": "A", "crop": "apple", "area_ha": 4, "area_ac": 10}]
    with pytest.raises(FarmFileError, match="not both"):
        parse_farm(base_farm(blocks=blocks))


def test_zone_without_rate_is_reported():
    blocks = [{"id": "a", "name": "A", "crop": "apple", "area_ha": 1, "sprinkler_zones": [{"id": "z", "area_ha": 1}]}]
    with pytest.raises(FarmFileError, match="needs an area and an application rate"):
        parse_farm(base_farm(blocks=blocks))


def test_forecast_url_in_farm_file():
    farm = parse_farm({"farm": {"name": "T", "lat": 46.0, "lon": -120.0,
                                "forecast_url": "https://api.weather.gov/gridpoints/OTX/50,73"}})
    assert farm.forecast_url.endswith("50,73")
    with pytest.raises(FarmFileError, match="forecast_url"):
        parse_farm({"farm": {"name": "T", "lat": 46.0, "lon": -120.0, "forecast_url": "ftp://x"}})


def test_controller_ids_must_be_unique():
    blocks = [
        {"id": b, "name": b, "crop": "apple", "area_ha": 1, "wind_machines": [{"id": f"w{b}", "controller_id": "C-1"}]}
        for b in ("a", "b")
    ]
    with pytest.raises(FarmFileError, match="duplicate controller"):
        parse_farm(base_farm(blocks=blocks))


def test_controller_ids_reach_the_farm(hillside_farm):
    assert hillside_farm.controllers == {"wm-3": "FT-2231"}
