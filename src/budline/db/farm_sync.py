from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from budline.config.farm_file import Farm
from budline.db.models import BlockRow, BlockStationRow, EquipmentRow, FarmRow, StationRow, SupplyRow
from budline.engine.model import Block, StationLink
from budline.equipment import codec

_REPORT_LIST = {"create": "created", "update": "updated", "archive": "archived", "remove": "removed"}


@dataclass(frozen=True)
class Change:
    """One thing sync would do. fields maps a column to (current, wanted); empty for archive and remove."""

    action: str
    label: str
    fields: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    apply: Callable[[], None] = field(default=lambda: None, compare=False, repr=False)

    def describe(self) -> str:
        if self.action != "update" or not self.fields:
            return f"{self.action:8} {self.label}"
        parts = ", ".join(f"{k} {_show(old)} -> {_show(new)}" for k, (old, new) in sorted(self.fields.items()))
        return f"{self.action:8} {self.label}: {parts}"


def _show(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, dict):
        return "{...}"
    return repr(v) if isinstance(v, str) else str(v)


@dataclass
class SyncPlan:
    farm_id: int | None
    changes: list[Change] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.changes)

    def labels(self, action: str) -> list[str]:
        return [c.label for c in self.changes if c.action == action]


@dataclass
class SyncReport:
    farm_id: int
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.created or self.updated or self.archived or self.removed)


def _diff(row, values: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    return {k: (getattr(row, k), v) for k, v in values.items() if getattr(row, k) != v}


def _set(row, values: dict[str, Any]) -> None:
    for k, v in values.items():
        setattr(row, k, v)


def _new(values: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    return {k: (None, v) for k, v in values.items()}


class _Planner:
    """Works out changes against the current rows without touching them; each change carries its own apply.

    Rows that do not exist yet are created at apply time and parked in the
    lookup dicts, so later changes (a link to a new station, equipment on a
    new block) find them by code when they run.
    """

    def __init__(self, session: Session, farm: Farm, now: datetime) -> None:
        self.session = session
        self.farm = farm
        self.now = now
        self.changes: list[Change] = []
        self.farm_row = session.scalar(select(FarmRow).where(FarmRow.name == farm.name))
        self.stations: dict[str, StationRow] = {}
        self.supplies: dict[str, SupplyRow] = {}
        self.blocks: dict[str, BlockRow] = {}
        if self.farm_row is not None:
            self._load(self.farm_row.id)

    def _load(self, fid: int) -> None:
        self.stations = {s.code: s for s in self.session.scalars(select(StationRow).where(StationRow.farm_id == fid))}
        self.supplies = {s.code: s for s in self.session.scalars(select(SupplyRow).where(SupplyRow.farm_id == fid))}
        blocks = self.session.scalars(
            select(BlockRow)
            .where(BlockRow.farm_id == fid)
            .options(selectinload(BlockRow.links).selectinload(BlockStationRow.station),
                     selectinload(BlockRow.equipment))
        )
        self.blocks = {b.code: b for b in blocks}

    def add(self, action: str, label: str, fields: dict | None, apply: Callable[[], None]) -> None:
        self.changes.append(Change(action, label, fields or {}, apply))

    def farm_id(self) -> int:
        return self.farm_row.id

    def upsert(self, current: dict, code: str, make: Callable[[], Any], label: str, values: dict[str, Any]) -> None:
        row = current.get(code)
        if row is None:
            def create() -> None:
                fresh = make()
                _set(fresh, values)
                self.session.add(fresh)
                current[code] = fresh

            self.add("create", label, _new(values), create)
        elif changed := _diff(row, values):
            self.add("update", label, changed, lambda: _set(row, values))

    def retire(self, current: dict, wanted, flag: str, value: Any, prefix: str) -> None:
        for code, row in current.items():
            if code not in wanted and getattr(row, flag) != value:
                self.add("archive", f"{prefix}:{code}", None, lambda row=row: setattr(row, flag, value))

    def plan(self) -> SyncPlan:
        f = self.farm
        values = dict(timezone=str(f.tz), lat=f.lat, lon=f.lon, forecast_url=f.forecast_url,
                      auto_control=f.auto_control)
        if self.farm_row is None:
            def create_farm() -> None:
                self.farm_row = FarmRow(name=f.name, **values)
                self.session.add(self.farm_row)
                self.session.flush()

            self.add("create", f"farm:{f.name}", _new(values), create_farm)
        elif changed := _diff(self.farm_row, values):
            row = self.farm_row
            self.add("update", f"farm:{f.name}", changed, lambda: _set(row, values))
        self._stations()
        self._supplies()
        self._blocks()
        return SyncPlan(self.farm_row.id if self.farm_row is not None else None, self.changes)

    def _stations(self) -> None:
        for code, e in self.farm.stations.items():
            values = dict(format=e.format, upper_column=e.upper_column, elevation_m=e.elevation_m,
                          canopy_height_m=e.canopy_height_m, upper_height_m=e.upper_height_m, active=True)
            self.upsert(self.stations, code, lambda code=code: StationRow(farm_id=self.farm_id(), code=code),
                        f"station:{code}", values)
        self.retire(self.stations, self.farm.stations, "active", False, "station")

    def _supplies(self) -> None:
        for code, e in self.farm.supplies.items():
            values = dict(kind=e.kind, unit=e.unit, capacity=e.capacity, low_mark=e.low_mark)
            self.upsert(self.supplies, code, lambda code=code: SupplyRow(farm_id=self.farm_id(), code=code),
                        f"supply:{code}", values)

    def _blocks(self) -> None:
        for code, b in self.farm.blocks.items():
            values = dict(name=b.name, crop=b.crop, variety=b.variety, area_ha=b.area_ha, lat=b.lat, lon=b.lon,
                          elevation_m=b.elevation_m, cold_offset_c=b.cold_offset_c, tags=sorted(b.tags),
                          archived=False)
            existing = self.blocks.get(code)
            self.upsert(self.blocks, code,
                        lambda code=code: BlockRow(farm_id=self.farm_id(), code=code, links=[], equipment=[]),
                        f"block:{code}", values)
            self._links(code, b, existing)
            self._equipment(code, b, existing)
        self.retire(self.blocks, self.farm.blocks, "archived", True, "block")

    def _links(self, code: str, block: Block, br: BlockRow | None) -> None:
        current = {lk.station.code: lk for lk in br.links} if br is not None else {}
        wanted = {link.station_id: link for link in block.stations}
        for st_code, lk in current.items():
            if st_code not in wanted:
                self.add("remove", f"link:{code}/{st_code}", None, lambda lk=lk: br.links.remove(lk))
        for st_code, link in wanted.items():
            values = dict(weight=link.weight, offset_c=link.offset_c)
            label = f"link:{code}/{st_code}"
            lk = current.get(st_code)
            if lk is None:
                def create(st_code=st_code, values=values) -> None:
                    self.blocks[code].links.append(BlockStationRow(station=self.stations[st_code], **values))

                self.add("create", label, _new(values), create)
            elif changed := _diff(lk, values):
                self.add("update", label, changed, lambda lk=lk, values=values: _set(lk, values))

    def _equipment(self, code: str, block: Block, br: BlockRow | None) -> None:
        current = {e.code: e for e in br.equipment} if br is not None else {}
        wanted = {codec.code_of(i): i for i in (*block.wind_machines, *block.sprinkler_zones, *block.heaters)}
        now = self.now
        for eq_code, eq in current.items():
            if eq_code not in wanted and eq.retired_at is None:
                self.add("archive", f"equipment:{eq_code}", None, lambda eq=eq: setattr(eq, "retired_at", now))
        for eq_code, item in wanted.items():
            values = dict(kind=codec.kind_of(item), spec=codec.to_spec(item),
                          supply=self.farm.supply_of.get(eq_code), controller_id=self.farm.controllers.get(eq_code),
                          retired_at=None)
            eq = current.get(eq_code)
            if eq is None:
                def create(eq_code=eq_code, values=values) -> None:
                    row = EquipmentRow(code=eq_code)
                    _set(row, values)
                    self.blocks[code].equipment.append(row)

                self.add("create", f"equipment:{eq_code}", _new(values), create)
            elif changed := _diff(eq, values):
                self.add("update", f"equipment:{eq_code}", changed, lambda eq=eq, values=values: _set(eq, values))


def plan_sync(session: Session, farm: Farm, now: datetime | None = None) -> SyncPlan:
    """What sync_farm would change, without changing anything."""
    return _Planner(session, farm, now or datetime.now(UTC)).plan()


def sync_farm(session: Session, farm: Farm, now: datetime | None = None) -> SyncReport:
    """Make the database match the farm file.

    Nothing with history is deleted. Blocks and stations missing from the
    file are archived or deactivated, equipment is retired, so run logs and
    readings stay reportable. Links between blocks and stations carry no
    history and are simply removed.
    """
    planner = _Planner(session, farm, now or datetime.now(UTC))
    plan = planner.plan()
    lists: dict[str, list[str]] = {name: [] for name in _REPORT_LIST.values()}
    for change in plan.changes:
        change.apply()
        if change.label.startswith(("farm:", "station:", "supply:")):
            session.flush()
        lists[_REPORT_LIST[change.action]].append(change.label)
    session.flush()
    return SyncReport(planner.farm_row.id, **lists)


def load_blocks(session: Session, farm_id: int, include_archived: bool = False) -> dict[str, Block]:
    stmt = (
        select(BlockRow)
        .where(BlockRow.farm_id == farm_id)
        .options(selectinload(BlockRow.links).selectinload(BlockStationRow.station), selectinload(BlockRow.equipment))
    )
    if not include_archived:
        stmt = stmt.where(BlockRow.archived.is_(False))
    out: dict[str, Block] = {}
    for br in session.scalars(stmt):
        out[br.code] = block_from_row(br)
    return out


def block_from_row(br: BlockRow) -> Block:
    grouped: dict[str, list] = {k: [] for k in codec.KINDS}
    for eq in sorted(br.equipment, key=lambda e: e.code):
        if eq.out_of_service or eq.retired_at is not None:
            continue
        grouped[eq.kind].append(codec.from_spec(eq.kind, eq.code, eq.spec))
    return Block(
        block_id=br.code,
        name=br.name,
        crop=br.crop,
        variety=br.variety,
        area_ha=br.area_ha,
        lat=br.lat,
        lon=br.lon,
        elevation_m=br.elevation_m,
        cold_offset_c=br.cold_offset_c,
        stations=tuple(
            StationLink(lk.station.code, lk.weight, lk.offset_c)
            for lk in sorted(br.links, key=lambda x: x.station.code)
            if lk.station.active
        ),
        wind_machines=tuple(grouped[codec.WIND]),
        sprinkler_zones=tuple(grouped[codec.SPRINKLER]),
        heaters=tuple(grouped[codec.HEATER]),
        tags=frozenset(br.tags or ()),
    )
