from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date

from budline.phenology.degree_days import (
    APPLE_RED_DELICIOUS_F,
    DailyExtremes,
    DegreeDayModel,
    PhenologyModel,
    StageEstimate,
    StageMilestone,
    fahrenheit_milestones,
    stage_from_gdd,
)

BASE_43F = round((43 - 32) * 5 / 9, 2)


def apple_model(season: int) -> PhenologyModel:
    return PhenologyModel(
        crop="apple",
        model=DegreeDayModel(base_c=BASE_43F, biofix=date(season, 1, 1)),
        milestones=fahrenheit_milestones(APPLE_RED_DELICIOUS_F),
    )


MODELS: dict[str, Callable[[int], PhenologyModel]] = {"apple": apple_model}


def model_for(crop: str, season: int) -> PhenologyModel | None:
    factory = MODELS.get(crop.strip().lower())
    return factory(season) if factory else None


def anchor_gdd(milestones: Sequence[StageMilestone], stage: str, progress: float) -> float | None:
    ordered = sorted(milestones, key=lambda m: m.gdd)
    for i, m in enumerate(ordered):
        if m.stage != stage:
            continue
        nxt = ordered[i + 1].gdd if i + 1 < len(ordered) else m.gdd
        return m.gdd + progress * (nxt - m.gdd)
    return None


def anchored_estimate(
    pm: PhenologyModel,
    stage: str,
    progress: float,
    days_since: Sequence[DailyExtremes],
) -> StageEstimate | None:
    """Carry a scouted stage forward with the heat accumulated since it was seen."""
    start = anchor_gdd(pm.milestones, stage, progress)
    if start is None:
        return None
    gained = sum(pm.model.daily(d.tmin_c, d.tmax_c) for d in days_since)
    return stage_from_gdd(pm.milestones, start + gained)
