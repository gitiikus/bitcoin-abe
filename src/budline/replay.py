from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.config.settings import Settings
from budline.db.models import BlockRow, EquipmentRow, EquipmentRunRow, FarmRow
from budline.engine import EquipmentRules, RiskLevel
from budline.equipment.base import Verdict
from budline.evaluation import assess_snapshot, current_stage
from budline.phenology import DEFAULT_TABLES
from budline.reports.equipment_use import clipped_hours
from budline.snapshot import LOOKBACK, FarmSnapshot, external_projection, primary_station_pk
from budline.solar import Night, frost_night

DEFAULT_STEP = timedelta(minutes=10)
TAIL = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class Step:
    at: datetime
    canopy_c: float | None
    level: RiskLevel
    starts: tuple[str, ...]
    stops: tuple[str, ...]
    running: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Run:
    equipment: str
    started_at: datetime
    stopped_at: datetime | None

    def hours(self, until: datetime) -> float:
        return ((self.stopped_at or until) - self.started_at).total_seconds() / 3600.0


@dataclass(frozen=True, slots=True)
class RunComparison:
    equipment: str
    engine_start: datetime | None
    actual_start: datetime | None
    engine_hours: float
    actual_hours: float

    @property
    def start_gap_min(self) -> int | None:
        """Minutes the crew started after the engine would have (negative means earlier)."""
        if self.engine_start is None or self.actual_start is None:
            return None
        return int((self.actual_start - self.engine_start).total_seconds() // 60)

    @property
    def verdict(self) -> str:
        if self.engine_start is None and self.actual_start is None:
            return "not needed, not run"
        if self.engine_start is None:
            return "run by hand though the engine would not have started it"
        if self.actual_start is None:
            return "engine would have started it; nobody did"
        gap = self.start_gap_min
        if abs(gap) <= 15:
            return "started about when the engine would have"
        return f"started {abs(gap)} min {'later' if gap > 0 else 'earlier'} than the engine would have"


@dataclass
class BlockReplay:
    block: str
    steps: list[Step] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)
    comparisons: list[RunComparison] = field(default_factory=list)

    @property
    def peak(self) -> RiskLevel:
        return max((s.level for s in self.steps), default=RiskLevel.CLEAR)


@dataclass
class NightReplay:
    farm: str
    night: Night
    step: timedelta
    blocks: dict[str, BlockReplay]


def _moments(night: Night, step: timedelta) -> list[datetime]:
    out, t = [], night.sunset
    while t <= night.sunrise + TAIL:
        out.append(t)
        t += step
    return out


def _actual_runs(session: Session, farm_id: int, night: Night) -> dict[str, dict[str, list[EquipmentRunRow]]]:
    rows = session.execute(
        select(BlockRow.code, EquipmentRow.code, EquipmentRunRow)
        .join(EquipmentRow, EquipmentRow.block_id == BlockRow.id)
        .join(EquipmentRunRow, EquipmentRunRow.equipment_id == EquipmentRow.id)
        .where(
            BlockRow.farm_id == farm_id,
            EquipmentRunRow.started_at <= night.sunrise + TAIL,
            (EquipmentRunRow.stopped_at.is_(None)) | (EquipmentRunRow.stopped_at >= night.sunset),
        )
    ).all()
    out: dict[str, dict[str, list[EquipmentRunRow]]] = {}
    for block, code, run in rows:
        out.setdefault(block, {}).setdefault(code, []).append(run)
    return out


def _compare(equipment: Iterable[str], engine: list[Run], actual: dict[str, list[EquipmentRunRow]],
             end: datetime) -> list[RunComparison]:
    out = []
    for code in sorted(equipment):
        mine = [r for r in engine if r.equipment == code]
        theirs = actual.get(code, [])
        out.append(
            RunComparison(
                equipment=code,
                engine_start=min((r.started_at for r in mine), default=None),
                actual_start=min((r.started_at for r in theirs), default=None),
                engine_hours=round(sum(r.hours(end) for r in mine), 2),
                actual_hours=round(sum(clipped_hours(r.started_at, r.stopped_at, r.started_at, end, end)
                                       for r in theirs), 2),
            )
        )
    return out


def replay_night(
    session: Session,
    farm_id: int,
    evening: date,
    step: timedelta = DEFAULT_STEP,
    rules: EquipmentRules | None = None,
    settings: Settings | None = None,
    blocks: Iterable[str] | None = None,
) -> NightReplay:
    """Run the engine through a stored night as if it were live, without writing anything.

    Each step only sees readings up to that moment. Equipment the engine
    starts stays running in the replay until the engine stops it, so the
    stop rules (sunrise hold, minimum runtime) behave as they would have.
    The result sits next to the runs the crew actually logged.
    """
    farm = session.get(FarmRow, farm_id)
    if farm is None:
        raise LookupError(f"farm {farm_id} not found")
    if step < timedelta(minutes=1):
        raise ValueError("step must be at least a minute")
    night = frost_night(evening, farm.lat, farm.lon)
    end = night.sunrise + TAIL
    full = FarmSnapshot.load(session, farm_id, end, since=night.sunset - LOOKBACK)
    full.night = night
    wanted = set(blocks) if blocks is not None else set(full.blocks)
    unknown = wanted - set(full.blocks)
    if unknown:
        raise LookupError(f"no block {sorted(unknown)[0]!r}")
    full.blocks = {k: v for k, v in full.blocks.items() if k in wanted}
    tz = ZoneInfo(farm.timezone)
    stages = {
        code: current_stage(session, full.block_pks[code], b, DEFAULT_TABLES, night.sunset, tz,
                            primary_station_pk(full, b))
        for code, b in full.blocks.items()
    }
    external = external_projection(session, farm_id, night, night.sunset)
    running: dict[str, dict[str, datetime]] = {code: {} for code in full.blocks}
    out = {code: BlockReplay(code) for code in full.blocks}
    for moment in _moments(night, step):
        view = full.as_of(moment)
        for code, a, _ in assess_snapshot(session, view, moment, running, settings=settings, stages=stages,
                                          external=external, rules=rules):
            starts = tuple(sorted(a.with_verdict(Verdict.START)))
            stops = tuple(sorted(a.with_verdict(Verdict.STOP)))
            on = running[code]
            for eq in starts:
                on.setdefault(eq, moment)
            for eq in stops:
                began = on.pop(eq, None)
                if began is not None:
                    out[code].runs.append(Run(eq, began, moment))
            out[code].steps.append(Step(moment, a.canopy.temp_c, a.level, starts, stops, tuple(sorted(on))))
    actual = _actual_runs(session, farm_id, night)
    for code, rep in out.items():
        rep.runs.extend(Run(eq, began, None) for eq, began in running[code].items())
        rep.runs.sort(key=lambda r: (r.started_at, r.equipment))
        rep.comparisons = _compare(full.blocks[code].equipment_ids, rep.runs, actual.get(code, {}), end)
    return NightReplay(farm.name, night, step, out)


def timeline_rows(rep: BlockReplay, every: int = 1) -> list[Step]:
    """Steps worth printing: every nth, plus any step where something changed."""
    keep = []
    for i, s in enumerate(rep.steps):
        if i % every == 0 or s.starts or s.stops or (keep and keep[-1].level != s.level):
            keep.append(s)
    return keep
