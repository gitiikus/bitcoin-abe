import dataclasses

import pytest
from sqlalchemy import func, select

from budline.config import parse_farm
from budline.db import load_blocks, sync_farm
from budline.db.models import BlockRow, EquipmentRow, StationRow
from budline.equipment import codec
from budline.equipment.heater import HeaterKind, HeaterSet
from budline.equipment.sprinkler import SprinklerZone
from budline.equipment.wind_machine import WindMachine


def test_first_sync_creates_everything(db, hillside_farm):
    with db.transaction() as s:
        report = sync_farm(s, hillside_farm)
        assert "farm:Hillside Orchards" in report.created
        assert {"station:nw-tower", "station:hilltop", "block:b7", "block:c2"} <= set(report.created)
        assert s.scalar(select(func.count()).select_from(EquipmentRow)) == 3


def test_second_sync_is_a_noop(farm_db, hillside_farm):
    db, _ = farm_db
    with db.transaction() as s:
        report = sync_farm(s, hillside_farm)
        assert not report.changed, report


def test_roundtrip_blocks_match_file(farm_db, hillside_farm):
    db, farm_id = farm_db
    with db.transaction() as s:
        loaded = load_blocks(s, farm_id)
    assert set(loaded) == {"b7", "c2"}
    for code, block in hillside_farm.blocks.items():
        got = loaded[code]
        assert got.stations == tuple(sorted(block.stations, key=lambda x: x.station_id))
        assert got.wind_machines == block.wind_machines
        assert got.sprinkler_zones == block.sprinkler_zones
        assert got.heaters == block.heaters
        assert got.tags == block.tags
        assert got.cold_offset_c == block.cold_offset_c


def test_removed_block_is_archived_and_station_deactivated(db, hillside_farm):
    with db.transaction() as s:
        farm_id = sync_farm(s, hillside_farm).farm_id
    smaller = dataclasses.replace(
        hillside_farm,
        blocks={"b7": hillside_farm.blocks["b7"]},
        stations={"nw-tower": hillside_farm.stations["nw-tower"]},
    )
    with db.transaction() as s:
        report = sync_farm(s, smaller)
        assert "block:c2" in report.archived
        assert "station:hilltop" in report.archived
    with db.transaction() as s:
        assert set(load_blocks(s, farm_id)) == {"b7"}
        assert set(load_blocks(s, farm_id, include_archived=True)) == {"b7", "c2"}
        assert s.scalar(select(BlockRow).where(BlockRow.code == "c2")).archived
        assert not s.scalar(select(StationRow).where(StationRow.code == "hilltop")).active


def test_equipment_change_updates_spec(farm_db, hillside_farm):
    db, _ = farm_db
    b7 = hillside_farm.blocks["b7"]
    bigger = dataclasses.replace(b7, sprinkler_zones=(SprinklerZone("z7a", 3.0, 3.2),), wind_machines=())
    farm2 = dataclasses.replace(hillside_farm, blocks={**hillside_farm.blocks, "b7": bigger})
    with db.transaction() as s:
        report = sync_farm(s, farm2)
        assert "equipment:z7a" in report.updated
        assert "equipment:wm-3" in report.archived
        assert s.scalar(select(EquipmentRow).where(EquipmentRow.code == "wm-3")).retired_at is not None
        z = s.scalar(select(EquipmentRow).where(EquipmentRow.code == "z7a"))
        assert z.spec["area_ha"] == 3.0
        assert z.water_source == "upper-pond"


def test_out_of_service_equipment_left_out(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        s.scalar(select(EquipmentRow).where(EquipmentRow.code == "wm-3")).out_of_service = True
    with db.transaction() as s:
        assert load_blocks(s, farm_id)["b7"].wind_machines == ()


@pytest.mark.parametrize(
    "item",
    [
        WindMachine("wm", coverage_radius_m=90, efficiency=0.35),
        SprinklerZone("z", 1.5, 2.8, rotation_s=45, under_tree=True),
        HeaterSet("h", HeaterKind.PELLET_CANDLE, 200, 1.0, kw_each=8.0),
    ],
)
def test_codec_roundtrip(item):
    back = codec.from_spec(codec.kind_of(item), codec.code_of(item), codec.to_spec(item))
    assert back == item


def test_codec_errors():
    with pytest.raises(codec.SpecError, match="missing"):
        codec.from_spec(codec.SPRINKLER, "z", {"area_ha": 1})
    with pytest.raises(codec.SpecError, match="unknown"):
        codec.from_spec("drone", "d", {})
    with pytest.raises(codec.SpecError):
        codec.from_spec(codec.HEATER, "h", {"kind": "candle", "count": 1, "area_ha": 1})
    with pytest.raises(TypeError):
        codec.kind_of("nope")


def test_parse_farm_and_sync_minimal(db):
    farm = parse_farm({"farm": {"name": "Tiny", "lat": 45, "lon": -122}})
    with db.transaction() as s:
        report = sync_farm(s, farm)
        assert report.created == ["farm:Tiny"]


def test_retired_equipment_keeps_runs_and_can_return(db, hillside_farm):
    from datetime import UTC, datetime

    from budline.db.models import EquipmentRunRow

    with db.transaction() as s:
        farm_id = sync_farm(s, hillside_farm).farm_id
        wm = s.scalar(select(EquipmentRow).where(EquipmentRow.code == "wm-3"))
        s.add(EquipmentRunRow(equipment=wm, started_at=datetime(2025, 4, 12, 9, tzinfo=UTC)))
    b7 = dataclasses.replace(hillside_farm.blocks["b7"], wind_machines=())
    without = dataclasses.replace(hillside_farm, blocks={**hillside_farm.blocks, "b7": b7})
    with db.transaction() as s:
        sync_farm(s, without)
        assert s.scalar(select(func.count()).select_from(EquipmentRunRow)) == 1
        assert load_blocks(s, farm_id)["b7"].wind_machines == ()
    with db.transaction() as s:
        report = sync_farm(s, hillside_farm)
        assert "equipment:wm-3" in report.updated
        assert [m.machine_id for m in load_blocks(s, farm_id)["b7"].wind_machines] == ["wm-3"]
