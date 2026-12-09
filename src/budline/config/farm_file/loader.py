from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from budline.config.farm_file.schema import (
    BlockEntry,
    FarmFileModel,
    FarmSection,
    StationEntry,
    SupplyEntry,
)
from budline.engine.model import Block, StationLink
from budline.equipment import WaterSource, codec
from budline.equipment import rules as rules_mod
from budline.phenology import DEFAULT_TABLES, TableRegistry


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
        try:
            farm.blocks[b.id] = _block(b, model.farm)
        except codec.SpecError as exc:
            raise FarmFileError([f"blocks.{b.id}: {exc}"]) from None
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


SPEC_SKIP = {"id", "source", "controller_id", "fuel_supply", "rules"}


def _entry_spec(kind: str, entry, farm: FarmSection) -> dict:
    spec = entry.model_dump(exclude=SPEC_SKIP)
    default = getattr(farm.rules, kind)
    tuned = rules_mod.layered(
        default.model_dump(exclude_none=True) if default else None,
        entry.rules.model_dump(exclude_none=True) if entry.rules else None,
    )
    if tuned:
        spec["rules"] = tuned
    return spec


def _block(b: BlockEntry, farm: FarmSection) -> Block:
    def build(kind: str, entries) -> list:
        return [codec.from_spec(kind, e.id, _entry_spec(kind, e, farm)) for e in entries]

    wind = build(codec.WIND, b.wind_machines)
    zones = build(codec.SPRINKLER, b.sprinkler_zones)
    heaters = build(codec.HEATER, b.heaters)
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
