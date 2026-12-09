from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from budline import units
from budline.engine.model import Block, StationLink
from budline.equipment import WaterSource, codec
from budline.equipment.base import PowerSource
from budline.equipment.heater import HeaterKind
from budline.phenology import DEFAULT_TABLES, TableRegistry


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FarmSection(_Strict):
    name: str
    timezone: str = "UTC"
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    forecast_url: str | None = Field(None, pattern=r"^(https?|file)://\S+$")
    auto_control: bool = False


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


class FarmFileError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class Farm:
    name: str
    tz: ZoneInfo
    lat: float
    lon: float
    forecast_url: str | None = None
    auto_control: bool = False
    stations: dict[str, StationEntry] = field(default_factory=dict)
    blocks: dict[str, Block] = field(default_factory=dict)
    water: dict[str, WaterSource] = field(default_factory=dict)
    supply_of: dict[str, str] = field(default_factory=dict)
    controllers: dict[str, str] = field(default_factory=dict)
    supplies: dict[str, SupplyEntry] = field(default_factory=dict)


def _format_errors(err: ValidationError) -> list[str]:
    out = []
    for e in err.errors():
        path = ""
        for part in e["loc"]:
            path += f"[{part}]" if isinstance(part, int) else (f".{part}" if path else str(part))
        msg = e["msg"].removeprefix("Value error, ")
        out.append(f"{path}: {msg}" if path else msg)
    return out


def parse_farm(data: dict, registry: TableRegistry = DEFAULT_TABLES) -> Farm:
    try:
        model = FarmFileModel.model_validate(data)
    except ValidationError as err:
        raise FarmFileError(_format_errors(err)) from None
    try:
        tz = ZoneInfo(model.farm.timezone)
    except Exception:
        raise FarmFileError([f"farm.timezone: unknown zone {model.farm.timezone!r}"]) from None

    problems = []
    for i, b in enumerate(model.blocks):
        try:
            registry.lookup(b.crop, b.variety)
        except KeyError as exc:
            problems.append(f"blocks[{i}].crop: {exc.args[0]}")
    if problems:
        raise FarmFileError(problems)

    farm = Farm(
        model.farm.name, tz, model.farm.lat, model.farm.lon, model.farm.forecast_url, model.farm.auto_control
    )
    farm.stations = {s.id: s for s in model.stations}
    farm.supplies = {x.id: x for x in model.supplies}
    for w in model.water_sources:
        stored = w.stored_m3 if w.stored_m3 is not None else float("inf")
        farm.water[w.id] = WaterSource(w.id, w.pump_m3_h, stored, w.recharge_m3_h)
    for b in model.blocks:
        farm.blocks[b.id] = _block(b, model.farm)
        for z in b.sprinkler_zones:
            if z.source:
                farm.supply_of[z.id] = z.source
        for e in (*b.wind_machines, *b.heaters):
            if e.fuel_supply:
                farm.supply_of[e.id] = e.fuel_supply
        for e in (*b.wind_machines, *b.sprinkler_zones, *b.heaters):
            if e.controller_id:
                farm.controllers[e.id] = e.controller_id
    return farm


def _block(b: BlockEntry, farm: FarmSection) -> Block:
    skip = {"id", "source", "controller_id", "fuel_supply"}
    wind = [codec.from_spec(codec.WIND, m.id, m.model_dump(exclude=skip)) for m in b.wind_machines]
    zones = [codec.from_spec(codec.SPRINKLER, z.id, z.model_dump(exclude=skip)) for z in b.sprinkler_zones]
    heaters = [codec.from_spec(codec.HEATER, h.id, h.model_dump(exclude=skip)) for h in b.heaters]
    return Block(
        block_id=b.id,
        name=b.name,
        crop=b.crop,
        variety=b.variety,
        area_ha=b.area_ha,
        lat=b.lat if b.lat is not None else farm.lat,
        lon=b.lon if b.lon is not None else farm.lon,
        elevation_m=b.elevation_m,
        cold_offset_c=b.cold_offset_c,
        stations=tuple(StationLink(s.id, s.weight, s.offset_c) for s in b.stations),
        wind_machines=tuple(wind),
        sprinkler_zones=tuple(zones),
        heaters=tuple(heaters),
        tags=frozenset(b.tags),
    )


def load_farm(path: str | Path, registry: TableRegistry = DEFAULT_TABLES) -> Farm:
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise FarmFileError([f"{Path(path).name}: {exc}"]) from None
    return parse_farm(data, registry)
