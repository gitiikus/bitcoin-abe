from datetime import timedelta

import pytest

from budline.equipment import codec
from budline.equipment.base import PowerSource
from budline.equipment.heater import HeaterKind, HeaterSet
from budline.equipment.sprinkler import SprinklerZone
from budline.equipment.wind_machine import WindMachine


@pytest.mark.parametrize(
    "item",
    [
        WindMachine("wm", coverage_radius_m=90, efficiency=0.35),
        WindMachine("wm-e", power=PowerSource.ELECTRIC, electric_kw=82, min_runtime=timedelta(minutes=45)),
        SprinklerZone("z", 1.5, 2.8, rotation_s=45, under_tree=True),
        HeaterSet("h", HeaterKind.PELLET_CANDLE, 200, 1.0, kw_each=8.0),
        HeaterSet("h2", HeaterKind.RETURN_STACK, 40, 1.0, burn_limit=timedelta(hours=7.5)),
    ],
)
def test_roundtrip(item):
    assert codec.from_spec(codec.kind_of(item), codec.code_of(item), codec.to_spec(item)) == item


def test_spec_shape_matches_the_farm_file():
    spec = codec.to_spec(WindMachine("wm", min_runtime=timedelta(minutes=40), power=PowerSource.PROPANE))
    assert spec["min_runtime_min"] == 40
    assert spec["power"] == "propane"
    assert "machine_id" not in spec and "rules" not in spec
    heater = codec.to_spec(HeaterSet("h", HeaterKind.PROPANE, 10, 1.0))
    assert heater["burn_hours"] is None
    assert heater["kind"] == "propane"


def test_old_specs_fill_defaults_and_ignore_extra_keys():
    item = codec.from_spec(codec.WIND, "wm", {"fuel_l_per_h": 31.0, "retired_note": "x"})
    assert item.fuel_l_per_h == 31.0
    assert item.min_runtime == timedelta(minutes=30)


@pytest.mark.parametrize(
    ("kind", "spec", "match"),
    [
        (codec.SPRINKLER, {"area_ha": 1}, "missing"),
        ("drone", {}, "unknown"),
        (codec.HEATER, {"kind": "candle", "count": 1, "area_ha": 1}, "candle"),
        (codec.WIND, {"efficiency": 2.0}, "efficiency"),
        (codec.WIND, {"rules": {"nope": 1}}, "unknown rule"),
    ],
)
def test_errors(kind, spec, match):
    with pytest.raises(codec.SpecError, match=match):
        codec.from_spec(kind, "x", spec)


def test_kind_and_code():
    z = SprinklerZone("z9", 1, 2)
    assert (codec.kind_of(z), codec.code_of(z)) == (codec.SPRINKLER, "z9")
    with pytest.raises(TypeError):
        codec.kind_of("nope")
