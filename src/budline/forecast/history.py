from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy.orm import Session

from budline.db import readings as repo
from budline.db.models import StationRow
from budline.forecast.overnight import MIN_CALIBRATION_NIGHTS, NightRecord, SiteFormula, calibrate_site
from budline.solar import frost_night
from budline.stations.series import Series


def night_records(
    session: Session, station: StationRow, lat: float, lon: float, last_evening: date, nights: int = 45
) -> list[NightRecord]:
    """Sunset temperature and dew point paired with the low that followed, for recent clear-enough nights.

    Nights missing a reading near sunset, or with fewer than a dozen readings
    overnight, are skipped rather than guessed.
    """
    out = []
    for i in range(nights):
        evening = last_evening - timedelta(days=i)
        n = frost_night(evening, lat, lon)
        series = Series(repo.readings_between(session, station, n.sunset - timedelta(minutes=45), n.sunrise))
        at_sunset = series.nearest(n.sunset, timedelta(minutes=45), field="air_temp_c")
        dew = at_sunset.resolved_dew_point() if at_sunset else None
        overnight = series.since(n.sunset)
        low = overnight.lowest("air_temp_c")
        if at_sunset is None or dew is None or low is None or len(overnight) < 12:
            continue
        out.append(NightRecord(evening, at_sunset.air_temp_c, dew, low[1]))
    return out


def formula_to_json(f: SiteFormula) -> dict:
    return {"intercept": f.intercept, "temp_coef": f.temp_coef, "dew_coef": f.dew_coef,
            "residual_sd": f.residual_sd, "nights": f.nights}


def formula_from_json(data: dict | None) -> SiteFormula | None:
    if not data:
        return None
    return SiteFormula(data["intercept"], data["temp_coef"], data["dew_coef"], data["residual_sd"], data["nights"])


def recalibrate(
    session: Session, station: StationRow, lat: float, lon: float, last_evening: date
) -> SiteFormula | None:
    records = night_records(session, station, lat, lon, last_evening)
    if len(records) < MIN_CALIBRATION_NIGHTS:
        return None
    formula = calibrate_site(records)
    station.site_formula = formula_to_json(formula)
    return formula
