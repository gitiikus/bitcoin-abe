from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from budline.phenology.degree_days import (
    DailyExtremes,
    DegreeDayModel,
    PhenologyModel,
    StageEstimate,
    StageMilestone,
    fahrenheit_milestones,
    stage_from_gdd,
)
from budline.phenology.tables import crop_key

APPLE_RED_DELICIOUS_F = (
    ("silver_tip", 41),
    ("green_tip", 76),
    ("half_inch_green", 108),
    ("tight_cluster", 167),
    ("first_pink", 213),
    ("full_pink", 241),
    ("first_bloom", 272),
    ("full_bloom", 332),
    ("post_bloom", 392),
)

BASE_43F = round((43 - 32) * 5 / 9, 2)
BASE_41F = round((41 - 32) * 5 / 9, 2)


@dataclass(frozen=True)
class ModelSpec:
    """Degree-day milestones for one crop, as published in Fahrenheit degree days.

    These are regional starting points. Scouted stages anchor the model each
    season, so a few days' bias here is corrected the first time someone
    walks the block.
    """

    crop: str
    base_c: float
    milestones_f: tuple[tuple[str, float], ...]
    chill_hours_needed: float = 0.0

    def model(self, season: int, biofix: date | None = None) -> PhenologyModel:
        return PhenologyModel(
            crop=self.crop,
            model=DegreeDayModel(base_c=self.base_c, biofix=biofix or date(season, 1, 1)),
            milestones=fahrenheit_milestones(self.milestones_f),
        )


SPECS: dict[str, ModelSpec] = {
    s.crop: s
    for s in (
        ModelSpec("apple", BASE_43F, tuple(APPLE_RED_DELICIOUS_F), chill_hours_needed=1000),
        ModelSpec(
            "pear",
            BASE_41F,
            (("scales_separate", 50), ("blossom_buds_exposed", 95), ("tight_cluster", 140), ("first_white", 190),
             ("full_white", 225), ("first_bloom", 255), ("full_bloom", 300), ("post_bloom", 360)),
            chill_hours_needed=900,
        ),
        ModelSpec(
            "sweet_cherry",
            BASE_41F,
            (("first_swell", 40), ("side_green", 85), ("green_tip", 120), ("tight_cluster", 160),
             ("open_cluster", 195), ("first_white", 230), ("first_bloom", 260), ("full_bloom", 310),
             ("post_bloom", 370)),
            chill_hours_needed=1100,
        ),
        ModelSpec(
            "peach",
            BASE_43F,
            (("first_swell", 35), ("calyx_green", 80), ("calyx_red", 125), ("first_pink", 175), ("first_bloom", 215),
             ("full_bloom", 260), ("post_bloom", 320)),
            chill_hours_needed=750,
        ),
    )
}


def apple_model(season: int) -> PhenologyModel:
    return SPECS["apple"].model(season)


ALIASES = {"cherry": "sweet_cherry", "nectarine": "peach"}


def spec_for(crop: str) -> ModelSpec | None:
    key = crop_key(crop)
    return SPECS.get(ALIASES.get(key, key))


def model_for(crop: str, season: int, biofix: date | None = None) -> PhenologyModel | None:
    spec = spec_for(crop)
    return spec.model(season, biofix) if spec else None


def chill_biofix(daily_chill: Sequence[tuple[date, float]], needed: float) -> date | None:
    """The day after accumulated chill hours reach the crop's need; heat before that does not count."""
    total = 0.0
    for day, hours in sorted(daily_chill):
        total += hours
        if needed and total >= needed:
            return day + timedelta(days=1)
    return None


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
