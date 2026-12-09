from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from budline.config.farm_file.schema import (
    BlockEntry,
    FarmSection,
    HeaterEntry,
    LinkEntry,
    SprinklerEntry,
    StationEntry,
    SupplyEntry,
    WaterEntry,
    WindMachineEntry,
)
from budline.db.models import BlockRow, BlockStationRow, FarmRow, StationRow, SupplyRow
from budline.equipment import WaterSource, codec

_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(k: str) -> str:
    return k if _BARE_KEY.match(k) else _string(k)


def _string(s: str) -> str:
    out = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{out}"'


def toml_value(v: Any) -> str:
    """The handful of TOML value types a farm file uses."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("farm files have no use for nan or inf")
        text = repr(v)
        return text if any(c in text for c in ".e") else text + ".0"
    if isinstance(v, str):
        return _string(v)
    if isinstance(v, Mapping):
        return "{ " + ", ".join(f"{_key(k)} = {toml_value(x)}" for k, x in v.items()) + " }"
    if isinstance(v, Iterable):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    raise TypeError(f"cannot write {type(v).__name__} to TOML")


def _trim(model: type[BaseModel], values: dict[str, Any]) -> dict[str, Any]:
    """Drop keys that hold their schema default, so the file only says what is particular to this farm."""
    out = {}
    for k, v in values.items():
        f = model.model_fields[k]
        if v is None or (not f.is_required() and v == f.default) or v == []:
            continue
        out[k] = v.value if hasattr(v, "value") else v
    return out


def _table(lines: list[str], header: str, values: Mapping[str, Any], indent: str = "") -> None:
    lines.append(f"{indent}{header}")
    for k, v in values.items():
        lines.append(f"{indent}{_key(k)} = {toml_value(v)}")
    lines.append("")


def _equipment_entries(br: BlockRow, supplies: set[str], water: set[str]) -> dict[str, list[tuple[dict, list[str]]]]:
    """Per kind, (entry values, comment lines) for live equipment on a block."""
    out: dict[str, list[tuple[dict, list[str]]]] = {codec.WIND: [], codec.SPRINKLER: [], codec.HEATER: []}
    for eq in sorted(br.equipment, key=lambda e: e.code):
        if eq.retired_at is not None:
            continue
        spec = eq.spec or {}
        notes: list[str] = []
        if eq.kind == codec.WIND:
            values = {"id": eq.code, "fuel_supply": eq.supply, "controller_id": eq.controller_id,
                      **{k: spec.get(k) for k in ("power", "hub_height_m", "coverage_radius_m", "fuel_l_per_h",
                                                  "electric_kw")}}
            entry = _trim(WindMachineEntry, values)
        elif eq.kind == codec.SPRINKLER:
            source = eq.supply if eq.supply in supplies | water else None
            if eq.supply and source is None:
                notes.append(f'# source = "{eq.supply}"  (pump spec not kept in the database; add [[water_sources]])')
            values = {"id": eq.code, "controller_id": eq.controller_id, "source": source,
                      **{k: spec.get(k) for k in ("area_ha", "rate_mm_h", "rotation_s", "under_tree")}}
            entry = _trim(SprinklerEntry, values)
        else:
            values = {"id": eq.code, "fuel_supply": eq.supply, "controller_id": eq.controller_id,
                      **{k: spec.get(k) for k in ("kind", "count", "area_ha", "burn_hours")}}
            entry = _trim(HeaterEntry, values)
        if eq.out_of_service:
            notes.append("# out of service at export time")
        out[eq.kind].append((entry, notes))
    return out


def _water_entry(w: WaterSource) -> dict[str, Any]:
    stored = None if math.isinf(w.stored_m3) else w.stored_m3
    return _trim(WaterEntry, {"id": w.source_id, "pump_m3_h": w.pump_m3_h, "stored_m3": stored,
                              "recharge_m3_h": w.recharge_m3_h})


def export_farm(session: Session, farm_id: int, water: Iterable[WaterSource] = ()) -> str:
    """Write a farm's live layout back out as a farm file the loader accepts.

    Archived blocks, inactive stations and retired equipment are left out.
    Pump specs for water sources are not stored, so pass them in (from the
    file they came from) or the zones' sources come out as comments.
    """
    farm = session.get(FarmRow, farm_id)
    if farm is None:
        raise LookupError(f"farm {farm_id} not found")
    water = list(water)
    lines = ["# exported by budline; edit and run `budline farm diff` before syncing", ""]
    _table(lines, "[farm]", {"name": farm.name, **_trim(FarmSection, {
        "timezone": farm.timezone, "lat": farm.lat, "lon": farm.lon, "forecast_url": farm.forecast_url,
        "auto_control": farm.auto_control})})

    stations = session.scalars(
        select(StationRow).where(StationRow.farm_id == farm_id, StationRow.active.is_(True)).order_by(StationRow.code)
    ).all()
    for st in stations:
        _table(lines, "[[stations]]", _trim(StationEntry, {
            "id": st.code, "format": st.format, "upper_column": st.upper_column, "elevation_m": st.elevation_m,
            "canopy_height_m": st.canopy_height_m, "upper_height_m": st.upper_height_m}))

    for w in water:
        _table(lines, "[[water_sources]]", _water_entry(w))

    supplies = session.scalars(select(SupplyRow).where(SupplyRow.farm_id == farm_id).order_by(SupplyRow.code)).all()
    for sp in supplies:
        _table(lines, "[[supplies]]", _trim(SupplyEntry, {
            "id": sp.code, "kind": sp.kind, "capacity": sp.capacity, "low_mark": sp.low_mark}))

    blocks = session.scalars(
        select(BlockRow)
        .where(BlockRow.farm_id == farm_id, BlockRow.archived.is_(False))
        .order_by(BlockRow.code)
        .options(selectinload(BlockRow.links).selectinload(BlockStationRow.station), selectinload(BlockRow.equipment))
    ).all()
    active = {s.code for s in stations}
    supply_codes = {s.code for s in supplies}
    water_codes = {w.source_id for w in water}
    for br in blocks:
        links = [
            _trim(LinkEntry, {"id": lk.station.code, "weight": lk.weight, "offset_c": lk.offset_c})
            for lk in sorted(br.links, key=lambda x: x.station.code)
            if lk.station.code in active
        ]
        values = _trim(BlockEntry, {
            "id": br.code, "name": br.name, "crop": br.crop, "variety": br.variety, "area_ha": br.area_ha,
            "elevation_m": br.elevation_m,
            "lat": None if br.lat == farm.lat else br.lat,
            "lon": None if br.lon == farm.lon else br.lon,
            "cold_offset_c": br.cold_offset_c, "tags": sorted(br.tags or [])})
        if links:
            values["stations"] = links
        _table(lines, "[[blocks]]", values)
        lines.pop()
        sections = (("wind_machines", codec.WIND), ("sprinkler_zones", codec.SPRINKLER), ("heaters", codec.HEATER))
        entries = _equipment_entries(br, supply_codes, water_codes)
        for name, kind in sections:
            for entry, notes in entries[kind]:
                lines.append("")
                _table(lines, f"[[blocks.{name}]]", entry, indent="  ")
                lines.pop()
                lines.extend(f"  {n}" for n in notes)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
