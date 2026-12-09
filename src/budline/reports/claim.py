from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from budline import damage
from budline.db.models import AssessmentRow, BlockRow, FarmRow, QcIssueRow, StationRow
from budline.reports.equipment_use import Prices, Usage, equipment_use
from budline.reports.export import damage_csv, events_csv, iso, rounded, to_csv, usage_csv
from budline.reports.frost_events import FrostEvent, farm_events


@dataclass(frozen=True, slots=True)
class ColdNight:
    block: str
    night_of: date
    min_canopy_c: float
    at: datetime
    t10_c: float

    @property
    def margin_c(self) -> float:
        return self.min_canopy_c - self.t10_c


@dataclass(frozen=True, slots=True)
class StationRecord:
    station: str
    last_seen_at: datetime | None
    warnings: int
    rejects: int


@dataclass
class ClaimPackage:
    farm: str
    timezone: str
    start: datetime
    end: datetime
    prepared_at: datetime
    events: list[FrostEvent] = field(default_factory=list)
    nights: list[ColdNight] = field(default_factory=list)
    usage: list[Usage] = field(default_factory=list)
    damage: list[tuple[str, damage.Comparison]] = field(default_factory=list)
    stations: list[StationRecord] = field(default_factory=list)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def blocks(self) -> list[str]:
        named = {e.block for e in self.events} | {n.block for n in self.nights}
        named |= {b for b, _ in self.damage} | {u.block for u in self.usage}
        return sorted(named)


def night_of(at: datetime, tz: tzinfo) -> date:
    """The evening a reading belongs to: anything before local noon counts toward the night before."""
    local = at.astimezone(tz)
    return local.date() if local.hour >= 12 else local.date() - timedelta(days=1)


def coldest_nights(session: Session, farm_id: int, start: datetime, end: datetime, tz: tzinfo) -> list[ColdNight]:
    rows = session.execute(
        select(BlockRow.code, AssessmentRow.evaluated_at, AssessmentRow.canopy_temp_c, AssessmentRow.t10_c)
        .join(BlockRow, BlockRow.id == AssessmentRow.block_id)
        .where(
            BlockRow.farm_id == farm_id,
            AssessmentRow.evaluated_at >= start,
            AssessmentRow.evaluated_at < end,
            AssessmentRow.canopy_temp_c.is_not(None),
        )
    ).all()
    coldest: dict[tuple[str, date], ColdNight] = {}
    for code, at, temp, t10 in rows:
        key = (code, night_of(at, tz))
        best = coldest.get(key)
        if best is None or temp < best.min_canopy_c:
            coldest[key] = ColdNight(code, key[1], temp, at, t10)
    return sorted(coldest.values(), key=lambda n: (n.night_of, n.block))


def station_records(session: Session, farm_id: int, start: datetime, end: datetime) -> list[StationRecord]:
    counts = {
        (sid, sev): n
        for sid, sev, n in session.execute(
            select(QcIssueRow.station_id, QcIssueRow.severity, func.count())
            .where(QcIssueRow.observed_at >= start, QcIssueRow.observed_at < end)
            .group_by(QcIssueRow.station_id, QcIssueRow.severity)
        )
    }
    stations = session.scalars(select(StationRow).where(StationRow.farm_id == farm_id).order_by(StationRow.code))
    return [
        StationRecord(st.code, st.last_seen_at, counts.get((st.id, "warn"), 0), counts.get((st.id, "reject"), 0))
        for st in stations
    ]


def build_claim(
    session: Session,
    farm_id: int,
    start: datetime,
    end: datetime,
    now: datetime,
    visible: Callable[[str], bool] = lambda block: True,
) -> ClaimPackage:
    """Gather what an adjuster asks for after a frost, limited to the blocks the caller may see.

    Station records stay farm wide on purpose: the insurer wants to know the
    sensors were working, whichever block the claim is for.
    """
    farm = session.get(FarmRow, farm_id)
    tz = ZoneInfo(farm.timezone)
    first, last = start.astimezone(tz).date(), end.astimezone(tz).date()
    return ClaimPackage(
        farm=farm.name,
        timezone=farm.timezone,
        start=start,
        end=end,
        prepared_at=now,
        events=[e for e in farm_events(session, farm_id, start, end) if visible(e.block)],
        nights=[n for n in coldest_nights(session, farm_id, start, end, tz) if visible(n.block)],
        usage=[u for u in equipment_use(session, farm_id, start, end, now) if visible(u.block)],
        damage=[(b, c) for b, c in damage.farm_comparisons(session, farm_id)
                if visible(b) and first <= c.night_of <= last],
        stations=station_records(session, farm_id, start, end),
    )


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def claim_summary(pkg: ClaimPackage, prices: Prices | None = None) -> dict:
    prices = prices or Prices()
    blocks = {b: {"events": 0, "worst_margin_c": None, "equipment_hours": 0.0, "buds_cut": 0, "buds_dead": 0}
              for b in pkg.blocks}
    for e in pkg.events:
        blocks[e.block]["events"] += 1
    for n in pkg.nights:
        worst = blocks[n.block]["worst_margin_c"]
        if worst is None or n.margin_c < worst:
            blocks[n.block]["worst_margin_c"] = round(n.margin_c, 2)
    for u in pkg.usage:
        blocks[u.block]["equipment_hours"] = round(blocks[u.block]["equipment_hours"] + u.hours, 2)
    for b, c in pkg.damage:
        blocks[b]["buds_cut"] += c.buds_cut
        blocks[b]["buds_dead"] += round(c.observed_kill * c.buds_cut)
    for row in blocks.values():
        row["observed_kill"] = round(row["buds_dead"] / row["buds_cut"], 3) if row["buds_cut"] else None
    return {
        "farm": pkg.farm,
        "timezone": pkg.timezone,
        "from": _iso(pkg.start),
        "to": _iso(pkg.end),
        "prepared_at": _iso(pkg.prepared_at),
        "blocks": blocks,
        "events": [{**e.as_dict(), "started_at": _iso(e.started_at), "ended_at": _iso(e.ended_at)}
                   for e in pkg.events],
        "equipment_cost": round(sum(u.cost(prices) for u in pkg.usage), 2),
        "stations": [{"station": s.station, "last_seen_at": _iso(s.last_seen_at), "warnings": s.warnings,
                      "rejects": s.rejects} for s in pkg.stations],
    }


def nights_csv(nights: list[ColdNight], tz: tzinfo) -> str:
    return to_csv(nights, [
        ("block", lambda n: n.block),
        ("night_of", lambda n: iso(n.night_of)),
        ("coldest_at", lambda n: iso(n.at, tz)),
        ("min_canopy_c", lambda n: rounded(n.min_canopy_c, 1)),
        ("t10_c", lambda n: rounded(n.t10_c, 1)),
        ("margin_c", lambda n: rounded(n.margin_c, 1)),
    ])


def stations_csv(rows: list[StationRecord]) -> str:
    return to_csv(rows, [
        ("station", lambda r: r.station),
        ("last_seen_at", lambda r: iso(r.last_seen_at)),
        ("qc_warnings", lambda r: r.warnings),
        ("qc_rejects", lambda r: r.rejects),
    ])


def claim_zip(pkg: ClaimPackage, prices: Prices | None = None) -> bytes:
    files = {
        "summary.json": json.dumps(claim_summary(pkg, prices), indent=2, sort_keys=True),
        "frost_events.csv": events_csv(pkg.events, pkg.tz),
        "coldest_nights.csv": nights_csv(pkg.nights, pkg.tz),
        "equipment.csv": usage_csv(pkg.usage, prices),
        "bud_cuttings.csv": damage_csv(pkg.damage),
        "stations.csv": stations_csv(pkg.stations),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def claim_filename(pkg: ClaimPackage) -> str:
    slug = "".join(ch if ch.isalnum() else "-" for ch in pkg.farm.lower()).strip("-")
    return f"{slug}-claim-{pkg.start.astimezone(pkg.tz).date()}-{pkg.end.astimezone(pkg.tz).date()}.zip"
