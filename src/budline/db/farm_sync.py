from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from budline.config.farm_file import Farm
from budline.db.models import BlockRow, BlockStationRow, EquipmentRow, FarmRow, StationRow
from budline.engine.model import Block, StationLink
from budline.equipment import codec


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


def _assign(row, report: SyncReport, label: str, **values) -> None:
    dirty = False
    for k, v in values.items():
        if getattr(row, k) != v:
            setattr(row, k, v)
            dirty = True
    if dirty and label not in report.created:
        report.updated.append(label)


def sync_farm(session: Session, farm: Farm, now: datetime | None = None) -> SyncReport:
    """Make the database match the farm file.

    Nothing with history is deleted. Blocks and stations missing from the
    file are archived or deactivated, equipment is retired, so run logs and
    readings stay reportable. Links between blocks and stations carry no
    history and are simply removed.
    """
    now = now or datetime.now(UTC)
    row = session.scalar(select(FarmRow).where(FarmRow.name == farm.name))
    if row is None:
        row = FarmRow(
            name=farm.name,
            timezone=str(farm.tz),
            lat=farm.lat,
            lon=farm.lon,
            forecast_url=farm.forecast_url,
            auto_control=farm.auto_control,
        )
        session.add(row)
        session.flush()
        report = SyncReport(row.id, created=[f"farm:{farm.name}"])
    else:
        report = SyncReport(row.id)
        _assign(
            row,
            report,
            f"farm:{farm.name}",
            timezone=str(farm.tz),
            lat=farm.lat,
            lon=farm.lon,
            forecast_url=farm.forecast_url,
            auto_control=farm.auto_control,
        )
    stations = _sync_stations(session, row.id, farm, report)
    _sync_blocks(session, row.id, farm, stations, report, now)
    session.flush()
    return report


def _sync_stations(session: Session, farm_id: int, farm: Farm, report: SyncReport) -> dict[str, StationRow]:
    stations = {s.code: s for s in session.scalars(select(StationRow).where(StationRow.farm_id == farm_id))}
    for code, entry in farm.stations.items():
        st = stations.get(code)
        if st is None:
            st = stations[code] = StationRow(farm_id=farm_id, code=code)
            session.add(st)
            report.created.append(f"station:{code}")
        _assign(
            st,
            report,
            f"station:{code}",
            format=entry.format,
            upper_column=entry.upper_column,
            elevation_m=entry.elevation_m,
            canopy_height_m=entry.canopy_height_m,
            upper_height_m=entry.upper_height_m,
            active=True,
        )
    for code, st in stations.items():
        if code not in farm.stations and st.active:
            st.active = False
            report.archived.append(f"station:{code}")
    session.flush()
    return stations


def _sync_blocks(session, farm_id: int, farm: Farm, stations, report: SyncReport, now: datetime) -> None:
    blocks = {
        b.code: b
        for b in session.scalars(
            select(BlockRow)
            .where(BlockRow.farm_id == farm_id)
            .options(selectinload(BlockRow.links), selectinload(BlockRow.equipment))
        )
    }
    for code, block in farm.blocks.items():
        br = blocks.get(code)
        if br is None:
            br = BlockRow(farm_id=farm_id, code=code, links=[], equipment=[])
            session.add(br)
            report.created.append(f"block:{code}")
        _assign(
            br,
            report,
            f"block:{code}",
            name=block.name,
            crop=block.crop,
            variety=block.variety,
            area_ha=block.area_ha,
            lat=block.lat,
            lon=block.lon,
            elevation_m=block.elevation_m,
            cold_offset_c=block.cold_offset_c,
            tags=sorted(block.tags),
            archived=False,
        )
        _sync_links(br, block, stations, report)
        _sync_equipment(br, block, farm, report, now)
    for code, br in blocks.items():
        if code not in farm.blocks and not br.archived:
            br.archived = True
            report.archived.append(f"block:{code}")


def _sync_links(br: BlockRow, block: Block, stations: dict[str, StationRow], report: SyncReport) -> None:
    wanted = {link.station_id: link for link in block.stations}
    current = {lk.station.code if lk.station else None: lk for lk in br.links}
    for code, lk in list(current.items()):
        if code not in wanted:
            br.links.remove(lk)
            report.removed.append(f"link:{br.code}/{code}")
    for code, link in wanted.items():
        lk = current.get(code)
        if lk is None:
            br.links.append(BlockStationRow(station=stations[code], weight=link.weight, offset_c=link.offset_c))
            report.created.append(f"link:{br.code}/{code}")
        else:
            _assign(lk, report, f"link:{br.code}/{code}", weight=link.weight, offset_c=link.offset_c)


def _sync_equipment(br: BlockRow, block: Block, farm: Farm, report: SyncReport, now) -> None:
    items = [*block.wind_machines, *block.sprinkler_zones, *block.heaters]
    wanted = {codec.code_of(i): i for i in items}
    current = {e.code: e for e in br.equipment}
    for code, eq in current.items():
        if code not in wanted and eq.retired_at is None:
            eq.retired_at = now
            report.archived.append(f"equipment:{code}")
    for code, item in wanted.items():
        eq = current.get(code)
        if eq is None:
            eq = EquipmentRow(code=code, kind=codec.kind_of(item))
            br.equipment.append(eq)
            report.created.append(f"equipment:{code}")
        _assign(
            eq,
            report,
            f"equipment:{code}",
            kind=codec.kind_of(item),
            spec=codec.to_spec(item),
            water_source=farm.zone_sources.get(code),
            controller_id=farm.controllers.get(code),
            retired_at=None,
        )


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
