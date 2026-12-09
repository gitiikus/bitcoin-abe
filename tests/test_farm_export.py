import dataclasses
import tomllib
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from budline.config import parse_farm
from budline.config.farm_file.export import export_farm, toml_value
from budline.db import plan_sync, sync_farm
from budline.db.models import EquipmentRow
from budline.equipment import SprinklerZone
from tests.api_support import auth

NOW = datetime(2025, 4, 13, 10, tzinfo=UTC)


def reload(text: str):
    return parse_farm(tomllib.loads(text))


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (True, "true"),
        (3, "3"),
        (4.0, "4.0"),
        (-0.6, "-0.6"),
        (1e-7, "1e-07"),
        ('say "hi"\n', '"say \\"hi\\"\\n"'),
        (["a", "b"], '["a", "b"]'),
        ({"id": "nw tower", "weight": 2.0}, '{ id = "nw tower", weight = 2.0 }'),
    ],
)
def test_toml_values(value, text):
    assert toml_value(value) == text


def test_toml_value_rejects_odd_things():
    with pytest.raises(ValueError):
        toml_value(float("nan"))
    with pytest.raises(TypeError):
        toml_value(object())


def test_round_trip_matches_the_fixture(farm_db, hillside_farm):
    db, farm_id = farm_db
    with db.transaction() as s:
        text = export_farm(s, farm_id, hillside_farm.water.values())
    again = reload(text)
    assert again.name == hillside_farm.name
    assert str(again.tz) == str(hillside_farm.tz)
    assert again.blocks == hillside_farm.blocks
    assert again.stations == hillside_farm.stations
    assert again.supplies == hillside_farm.supplies
    assert again.supply_of == hillside_farm.supply_of
    assert again.controllers == hillside_farm.controllers
    assert again.water == hillside_farm.water


def test_round_trip_is_a_no_op_sync(farm_db, hillside_farm):
    db, farm_id = farm_db
    with db.transaction() as s:
        text = export_farm(s, farm_id, hillside_farm.water.values())
    with db.transaction() as s:
        assert not plan_sync(s, reload(text), NOW).changed


def test_export_only_says_what_is_not_default(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        text = export_farm(s, farm_id)
    assert "canopy_height_m" not in text
    assert "weight = 1.0" not in text
    assert 'timezone = "America/Los_Angeles"' in text
    assert text.startswith("# exported by budline")


def test_unknown_water_source_becomes_a_comment(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        text = export_farm(s, farm_id)
    assert '# source = "upper-pond"' in text
    assert "z7a" in reload(text).blocks["b7"].equipment_ids


def test_imperial_inputs_come_back_metric(db):
    farm = parse_farm({
        "farm": {"name": "Acre Farm", "lat": 46.0, "lon": -120.0},
        "blocks": [{"id": "a", "name": "A", "crop": "pear", "area_ac": 10,
                    "sprinkler_zones": [{"id": "z", "area_ac": 5, "rate_gpm_per_acre": 50}]}],
    })
    with db.transaction() as s:
        farm_id = sync_farm(s, farm, NOW).farm_id
        text = export_farm(s, farm_id)
    assert "area_ac" not in text and "rate_gpm_per_acre" not in text
    assert reload(text).blocks == farm.blocks


def test_retired_and_archived_are_left_out(farm_db, hillside_farm):
    db, farm_id = farm_db
    b7 = dataclasses.replace(hillside_farm.blocks["b7"], wind_machines=())
    smaller = dataclasses.replace(hillside_farm, blocks={"b7": b7}, controllers={})
    with db.transaction() as s:
        sync_farm(s, smaller, NOW)
        assert s.scalar(select(EquipmentRow).where(EquipmentRow.code == "wm-3")).retired_at is not None
        text = export_farm(s, farm_id)
    again = reload(text)
    assert set(again.blocks) == {"b7"}
    assert again.blocks["b7"].wind_machines == ()
    assert "FT-2231" not in text


def test_out_of_service_is_noted(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        s.scalar(select(EquipmentRow).where(EquipmentRow.code == "z7a")).out_of_service = True
        text = export_farm(s, farm_id)
    assert "# out of service at export time" in text


def test_export_missing_farm(db):
    with db.transaction() as s:
        with pytest.raises(LookupError):
            export_farm(s, 99)


def test_plan_lists_field_changes_without_writing(farm_db, hillside_farm):
    db, _ = farm_db
    b7 = dataclasses.replace(hillside_farm.blocks["b7"], sprinkler_zones=(SprinklerZone("z7a", 3.0, 3.2),),
                             cold_offset_c=-1.0)
    changed = dataclasses.replace(hillside_farm, blocks={**hillside_farm.blocks, "b7": b7})
    with db.transaction() as s:
        plan = plan_sync(s, changed, NOW)
        text = [c.describe() for c in plan.changes]
        assert "update   block:b7: cold_offset_c -0.6 -> -1" in text
        assert any(t.startswith("update   equipment:z7a: spec") for t in text)
        assert plan.labels("update") == ["block:b7", "equipment:z7a"]
    with db.transaction() as s:
        assert plan_sync(s, changed, NOW).changed


def test_plan_on_empty_database(db, hillside_farm):
    with db.transaction() as s:
        plan = plan_sync(s, hillside_farm, NOW)
        assert plan.farm_id is None
        assert plan.labels("create")[0] == "farm:Hillside Orchards"
        assert "link:c2/hilltop" in plan.labels("create")
        assert sync_farm(s, hillside_farm, NOW).created == plan.labels("create")


def test_cli_export_diff_and_dry_run(cli, tmp_path):
    from tests.cli_support import FIX

    out = tmp_path / "back.toml"
    like = str(FIX / "farms" / "hillside.toml")
    assert "wrote" in cli("farm", "export", "1", "--out", str(out), "--like", like).output
    assert cli("farm", "diff", str(out)).output.strip() == "nothing to change"
    edited = tmp_path / "edited.toml"
    edited.write_text(out.read_text().replace("cold_offset_c = -0.6", "cold_offset_c = -0.9"))
    result = cli("farm", "diff", str(edited), ok=False)
    assert result.exit_code == 1
    assert "block:b7: cold_offset_c -0.6 -> -0.9" in result.output
    dry = cli("farm", "sync", "--dry-run", str(edited)).output
    assert "dry run, nothing saved" in dry
    assert cli("farm", "diff", str(edited), ok=False).exit_code == 1
    assert cli("farm", "export", "1").output.startswith("# exported by budline")


def test_api_farm_file(env):
    client, farm_id, p = env
    r = client.get(f"/farms/{farm_id}/farm-file", headers=auth(p["manager"]))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert reload(r.text).name == "Hillside Orchards"
    assert client.get(f"/farms/{farm_id}/farm-file", headers=auth(p["operator"])).status_code == 403
