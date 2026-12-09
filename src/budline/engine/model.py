from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from budline.equipment.heater import HeaterSet
from budline.equipment.sprinkler import SprinklerZone
from budline.equipment.wind_machine import WindMachine
from budline.phenology import CriticalTable, StageThreshold, TableRegistry


@dataclass(frozen=True, slots=True)
class StationLink:
    station_id: str
    weight: float = 1.0
    offset_c: float = 0.0

    def __post_init__(self) -> None:
        if self.weight <= 0:
            raise ValueError("station weight must be positive")


@dataclass(frozen=True, slots=True)
class StageState:
    """Where the buds are. Scouted stages beat modelled ones when both exist."""

    stage: str
    progress: float = 0.0
    scouted_at: datetime | None = None
    source: str = "model"

    def __post_init__(self) -> None:
        if not 0.0 <= self.progress <= 1.0:
            raise ValueError("stage progress must be within 0..1")


@dataclass(frozen=True)
class Block:
    block_id: str
    name: str
    crop: str
    area_ha: float
    lat: float
    lon: float
    variety: str | None = None
    elevation_m: float = 0.0
    stations: tuple[StationLink, ...] = ()
    cold_offset_c: float = 0.0
    wind_machines: tuple[WindMachine, ...] = ()
    sprinkler_zones: tuple[SprinklerZone, ...] = ()
    heaters: tuple[HeaterSet, ...] = ()
    tags: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if self.area_ha <= 0:
            raise ValueError("block area must be positive")
        ids = [s.station_id for s in self.stations]
        if len(ids) != len(set(ids)):
            raise ValueError(f"block {self.block_id} links a station twice")

    def table(self, registry: TableRegistry) -> CriticalTable:
        return registry.lookup(self.crop, self.variety)

    def threshold(self, registry: TableRegistry, stage: StageState) -> StageThreshold:
        return self.table(registry).interpolate(stage.stage, stage.progress)

    @property
    def equipment_ids(self) -> list[str]:
        return (
            [m.machine_id for m in self.wind_machines]
            + [z.zone_id for z in self.sprinkler_zones]
            + [h.set_id for h in self.heaters]
        )
