from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db.models import StationDayRow, StationRow
from budline.phenology.chill import season_utah
from budline.phenology.degree_days import DailyExtremes, DegreeDayModel
from budline.phenology.estimate import BASE_43F

FROST_LINES_C = (0.0, -2.2, -4.0)


@dataclass
class SeasonSummary:
    station: str
    season: int
    days: int
    coverage: float
    min_c: float | None
    min_on: date | None
    frost_days: dict[float, int]
    last_spring_frost: date | None
    first_autumn_frost: date | None
    chill_hours: float
    utah_units: float
    gdd_to_apr1: float

    def as_dict(self) -> dict:
        return {
            "station": self.station,
            "season": self.season,
            "days": self.days,
            "coverage": round(self.coverage, 2),
            "min_c": self.min_c,
            "min_on": self.min_on,
            "frost_days": {f"{k:g}": v for k, v in self.frost_days.items()},
            "last_spring_frost": self.last_spring_frost,
            "first_autumn_frost": self.first_autumn_frost,
            "chill_hours": round(self.chill_hours, 1),
            "utah_units": round(self.utah_units, 1),
            "gdd_to_apr1": round(self.gdd_to_apr1, 1),
        }


def summarise_season(station: str, season: int, rows: list[StationDayRow], south: bool = False) -> SeasonSummary:
    """One growing year from daily rollups. Chill counts from the autumn before (Sep 1) through spring.

    Spring is Jan to Jun and autumn Jul to Dec, flipped for the southern hemisphere.
    """
    year_rows = [r for r in rows if r.day.year == season and r.tmin_c is not None]
    lows = [(r.tmin_c, r.day) for r in year_rows]
    min_c, min_on = min(lows) if lows else (None, None)
    frost_days = {line: sum(1 for t, _ in lows if t <= line) for line in FROST_LINES_C}

    def spring(d: date) -> bool:
        return (d.month >= 7) if south else (d.month <= 6)

    frosty = [d for t, d in lows if t <= 0.0]
    last_spring = max((d for d in frosty if spring(d)), default=None)
    first_autumn = min((d for d in frosty if not spring(d)), default=None)
    chill_rows = [r for r in rows if date(season - 1, 9, 1) <= r.day < date(season, 4, 1)]
    gdd_model = DegreeDayModel(BASE_43F, biofix=date(season, 1, 1))
    gdd_days = [DailyExtremes(r.day, r.tmin_c, r.tmax_c) for r in year_rows if r.tmax_c is not None
                and r.day < date(season, 4, 1)]
    covered = [r.coverage for r in year_rows]
    return SeasonSummary(
        station=station,
        season=season,
        days=len(year_rows),
        coverage=sum(covered) / len(covered) if covered else 0.0,
        min_c=min_c,
        min_on=min_on,
        frost_days=frost_days,
        last_spring_frost=last_spring,
        first_autumn_frost=first_autumn,
        chill_hours=sum(r.chill_hours for r in chill_rows),
        utah_units=season_utah(r.utah_units for r in sorted(chill_rows, key=lambda x: x.day)),
        gdd_to_apr1=gdd_model.total(gdd_days),
    )


def farm_seasons(session: Session, farm_id: int, seasons: list[int], lat: float = 45.0) -> list[SeasonSummary]:
    stations = session.scalars(select(StationRow).where(StationRow.farm_id == farm_id).order_by(StationRow.code))
    out = []
    for st in stations:
        rows = session.scalars(
            select(StationDayRow)
            .where(StationDayRow.station_id == st.id, StationDayRow.day >= date(min(seasons) - 1, 9, 1),
                   StationDayRow.day <= date(max(seasons), 12, 31))
            .order_by(StationDayRow.day)
        ).all()
        for season in seasons:
            summary = summarise_season(st.code, season, list(rows), south=lat < 0)
            if summary.days:
                out.append(summary)
    return out
