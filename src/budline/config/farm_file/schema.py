from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from budline import units
from budline.equipment.base import PowerSource
from budline.equipment.heater import HeaterKind


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WindRulesEntry(_Strict):
    start_margin_c: float | None = Field(None, ge=-1, le=6)
    stop_margin_c: float | None = Field(None, ge=0, le=8)
    min_inversion_c: float | None = Field(None, ge=0, le=6)
    max_wind_mps: float | None = Field(None, gt=0, le=15)
    lockout_wind_mps: float | None = Field(None, gt=0, le=30)
    hold_after_sunrise_min: float | None = Field(None, ge=0, le=240)


class SprinklerRulesEntry(_Strict):
    start_margin_c: float | None = Field(None, ge=-1, le=6)
    min_after_sunrise_min: float | None = Field(None, ge=0, le=360)
    stop_wet_bulb_margin_c: float | None = Field(None, ge=-2, le=5)
    max_rotation_s: float | None = Field(None, gt=0, le=300)
    ice_load_warn_mm: float | None = Field(None, gt=0, le=200)


class HeaterRulesEntry(_Strict):
    light_margin_c: float | None = Field(None, ge=-1, le=6)
    out_margin_c: float | None = Field(None, ge=0, le=8)
    min_density_per_ha: float | None = Field(None, gt=0, le=500)


class FarmRules(_Strict):
    """Farm-wide defaults for each kind of equipment; a machine's own [rules] table wins key by key."""

    wind_machine: WindRulesEntry | None = None
    sprinkler_zone: SprinklerRulesEntry | None = None
    heater: HeaterRulesEntry | None = None


class FarmSection(_Strict):
    name: str
    timezone: str = "UTC"
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    forecast_url: str | None = Field(None, pattern=r"^(https?|file)://\S+$")
    auto_control: bool = False
    rules: FarmRules = FarmRules()


class StationEntry(_Strict):
    id: str = Field(min_length=1)
    format: Literal["toa5", "weatherlink", "csv", "push"] = "push"
    upper_column: str | None = None
    elevation_m: float = 0.0
    canopy_height_m: float = 1.5
    upper_height_m: float = 10.0




class LinkEntry(_Strict):
    id: str
    weight: float = Field(1.0, gt=0)
    offset_c: float = 0.0


class WindMachineEntry(_Strict):
    id: str
    fuel_supply: str | None = None
    controller_id: str | None = Field(None, min_length=3, max_length=64)
    power: PowerSource = PowerSource.DIESEL
    hub_height_m: float = 10.5
    coverage_radius_m: float = Field(110.0, gt=0)
    fuel_l_per_h: float = 28.0
    electric_kw: float = 0.0
    rules: WindRulesEntry | None = None


class SprinklerEntry(_Strict):
    id: str
    controller_id: str | None = Field(None, min_length=3, max_length=64)
    area_ha: float | None = Field(None, gt=0)
    area_ac: float | None = Field(None, gt=0, exclude=True)
    rate_mm_h: float | None = Field(None, gt=0)
    rate_gpm_per_acre: float | None = Field(None, gt=0, exclude=True)
    rotation_s: float = Field(60.0, gt=0)
    under_tree: bool = False
    source: str | None = None
    rules: SprinklerRulesEntry | None = None

    @model_validator(mode="before")
    @classmethod
    def _imperial(cls, data):
        if isinstance(data, dict):
            data = _one_of(data, "area_ha", "area_ac", units.acres_to_hectares)
            data = _one_of(data, "rate_mm_h", "rate_gpm_per_acre", units.gpm_per_acre_to_mm_per_hour)
        return data

    @model_validator(mode="after")
    def _required(self) -> SprinklerEntry:
        if self.area_ha is None or self.rate_mm_h is None:
            raise ValueError(f"zone {self.id} needs an area and an application rate")
        return self


class HeaterEntry(_Strict):
    id: str
    fuel_supply: str | None = None
    controller_id: str | None = Field(None, min_length=3, max_length=64)
    kind: HeaterKind
    count: int = Field(gt=0)
    area_ha: float = Field(gt=0)
    burn_hours: float | None = Field(None, gt=0)
    rules: HeaterRulesEntry | None = None


class BlockEntry(_Strict):
    id: str = Field(min_length=1)
    name: str
    crop: str
    variety: str | None = None
    area_ha: float = Field(gt=0)
    area_ac: float | None = Field(None, gt=0, exclude=True)
    elevation_m: float = 0.0
    lat: float | None = None
    lon: float | None = None
    cold_offset_c: float = 0.0
    stations: list[LinkEntry] = []
    wind_machines: list[WindMachineEntry] = []
    sprinkler_zones: list[SprinklerEntry] = []
    heaters: list[HeaterEntry] = []
    tags: list[str] = []

    @model_validator(mode="before")
    @classmethod
    def _imperial(cls, data):
        if isinstance(data, dict):
            data = _one_of(data, "area_ha", "area_ac", units.acres_to_hectares)
        return data


class SupplyEntry(_Strict):
    id: str
    kind: Literal["diesel", "propane", "water"]
    capacity: float = Field(gt=0)
    low_mark: float = Field(0.0, ge=0)

    @property
    def unit(self) -> str:
        return {"diesel": "L", "propane": "kg", "water": "m3"}[self.kind]


class WaterEntry(_Strict):
    id: str
    pump_m3_h: float = Field(gt=0)
    stored_m3: float | None = Field(None, ge=0)
    recharge_m3_h: float = Field(0.0, ge=0)


class FarmFileModel(_Strict):
    farm: FarmSection
    stations: list[StationEntry] = []
    blocks: list[BlockEntry] = []
    water_sources: list[WaterEntry] = []
    supplies: list[SupplyEntry] = []

    @model_validator(mode="after")
    def _cross_refs(self) -> FarmFileModel:
        station_ids = [s.id for s in self.stations]
        _unique("station", station_ids)
        _unique("block", [b.id for b in self.blocks])
        _unique("water source", [w.id for w in self.water_sources])
        _unique("supply", [x.id for x in self.supplies])
        equipment = [
            e.id for b in self.blocks for e in (*b.wind_machines, *b.sprinkler_zones, *b.heaters)
        ]
        _unique("equipment", equipment)
        _unique(
            "controller",
            [e.controller_id for b in self.blocks for e in (*b.wind_machines, *b.sprinkler_zones, *b.heaters)
             if e.controller_id],
        )
        known = set(station_ids)
        sources = {w.id for w in self.water_sources} | {x.id for x in self.supplies if x.kind == "water"}
        supplies = {x.id for x in self.supplies if x.kind != "water"}
        for b in self.blocks:
            for link in b.stations:
                if link.id not in known:
                    raise ValueError(f"block {b.id} links unknown station {link.id!r}")
            for z in b.sprinkler_zones:
                if z.source is not None and z.source not in sources:
                    raise ValueError(f"zone {z.id} draws from unknown water source {z.source!r}")
            for e in (*b.wind_machines, *b.heaters):
                if e.fuel_supply is not None and e.fuel_supply not in supplies:
                    raise ValueError(f"{e.id} burns from unknown supply {e.fuel_supply!r}")
        return self


def _one_of(data: dict, metric: str, imperial: str, convert) -> dict:
    has_metric, has_imperial = data.get(metric) is not None, data.get(imperial) is not None
    if has_metric and has_imperial:
        raise ValueError(f"give {metric} or {imperial}, not both")
    if has_imperial:
        data = {**data, metric: round(convert(float(data[imperial])), 4)}
    return data


def _unique(kind: str, ids: list[str]) -> None:
    seen: set[str] = set()
    for i in ids:
        if i in seen:
            raise ValueError(f"duplicate {kind} id {i!r}")
        seen.add(i)
