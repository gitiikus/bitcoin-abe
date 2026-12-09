from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from budline.units import f_to_c


@dataclass(frozen=True, slots=True)
class StageThreshold:
    code: str
    label: str
    t10_c: float
    t90_c: float

    def __post_init__(self) -> None:
        if self.t90_c > self.t10_c:
            raise ValueError(f"{self.code}: T90 must not be warmer than T10")

    def kill_fraction(self, temp_c: float) -> float:
        """Rough fraction of buds killed at a sustained 30 minute exposure.

        Linear between the T10 and T90 points, tapering to 0 and 1 outside them
        on the same slope. The published tables only give two points so anything
        fancier would be pretending.
        """
        if temp_c >= self.t10_c:
            span = self.t10_c - self.t90_c or 1.0
            over = (temp_c - self.t10_c) / span * 0.8
            return max(0.0, 0.10 - over * 0.125)
        if temp_c <= self.t90_c:
            span = self.t10_c - self.t90_c or 1.0
            under = (self.t90_c - temp_c) / span * 0.8
            return min(1.0, 0.90 + under * 0.125)
        frac = (self.t10_c - temp_c) / (self.t10_c - self.t90_c)
        return 0.10 + frac * 0.80


@dataclass(frozen=True)
class CriticalTable:
    crop: str
    source: str
    stages: tuple[StageThreshold, ...]
    _index: dict[str, int] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        codes = [s.code for s in self.stages]
        if len(set(codes)) != len(codes):
            raise ValueError(f"{self.crop}: duplicate stage codes")
        object.__setattr__(self, "_index", {c: i for i, c in enumerate(codes)})

    def __iter__(self) -> Iterator[StageThreshold]:
        return iter(self.stages)

    def __len__(self) -> int:
        return len(self.stages)

    def stage(self, code: str) -> StageThreshold:
        try:
            return self.stages[self._index[code]]
        except KeyError:
            raise KeyError(f"{self.crop} has no stage {code!r}") from None

    def position(self, code: str) -> int:
        self.stage(code)
        return self._index[code]

    def next_stage(self, code: str) -> StageThreshold | None:
        pos = self.position(code)
        if pos + 1 >= len(self.stages):
            return None
        return self.stages[pos + 1]

    def interpolate(self, code: str, progress: float) -> StageThreshold:
        """Blend toward the next stage when a block sits between two of them."""
        if not 0.0 <= progress <= 1.0:
            raise ValueError("progress must be within 0..1")
        current = self.stage(code)
        following = self.next_stage(code)
        if following is None or progress == 0.0:
            return current
        return StageThreshold(
            code=current.code,
            label=current.label,
            t10_c=current.t10_c + (following.t10_c - current.t10_c) * progress,
            t90_c=current.t90_c + (following.t90_c - current.t90_c) * progress,
        )


def _f_rows(rows: Iterable[tuple[str, str, float, float]]) -> tuple[StageThreshold, ...]:
    return tuple(
        StageThreshold(code=code, label=label, t10_c=round(f_to_c(t10), 2), t90_c=round(f_to_c(t90), 2))
        for code, label, t10, t90 in rows
    )


_WSU = "WSU Extension critical temperature charts (Ballard, Proebsting)"

APPLE = CriticalTable(
    crop="apple",
    source=_WSU,
    stages=_f_rows(
        [
            ("silver_tip", "Silver tip", 15, 2),
            ("green_tip", "Green tip", 18, 10),
            ("half_inch_green", "Half-inch green", 23, 15),
            ("tight_cluster", "Tight cluster", 27, 21),
            ("first_pink", "First pink", 28, 24),
            ("full_pink", "Full pink", 28, 25),
            ("first_bloom", "First bloom", 28, 25),
            ("full_bloom", "Full bloom", 28, 25),
            ("post_bloom", "Post bloom", 28, 25),
        ]
    ),
)

PEAR = CriticalTable(
    crop="pear",
    source=_WSU,
    stages=_f_rows(
        [
            ("scales_separate", "Scales separate", 15, 0),
            ("blossom_buds_exposed", "Blossom buds exposed", 20, 6),
            ("tight_cluster", "Tight cluster", 24, 15),
            ("first_white", "First white", 25, 19),
            ("full_white", "Full white", 26, 22),
            ("first_bloom", "First bloom", 27, 23),
            ("full_bloom", "Full bloom", 28, 24),
            ("post_bloom", "Post bloom", 28, 24),
        ]
    ),
)

SWEET_CHERRY = CriticalTable(
    crop="sweet_cherry",
    source=_WSU,
    stages=_f_rows(
        [
            ("first_swell", "First swell", 17, 5),
            ("side_green", "Side green", 22, 9),
            ("green_tip", "Green tip", 25, 14),
            ("tight_cluster", "Tight cluster", 26, 17),
            ("open_cluster", "Open cluster", 27, 21),
            ("first_white", "First white", 27, 24),
            ("first_bloom", "First bloom", 28, 25),
            ("full_bloom", "Full bloom", 28, 25),
            ("post_bloom", "Post bloom", 28, 25),
        ]
    ),
)

PEACH = CriticalTable(
    crop="peach",
    source=_WSU,
    stages=_f_rows(
        [
            ("first_swell", "First swell", 18, 1),
            ("calyx_green", "Calyx green", 21, 5),
            ("calyx_red", "Calyx red", 23, 9),
            ("first_pink", "First pink", 25, 15),
            ("first_bloom", "First bloom", 26, 21),
            ("full_bloom", "Full bloom", 27, 24),
            ("post_bloom", "Post bloom", 28, 25),
        ]
    ),
)

CRITICAL_TABLES: dict[str, CriticalTable] = {
    t.crop: t for t in (APPLE, PEAR, SWEET_CHERRY, PEACH)
}


def known_crops() -> list[str]:
    return sorted(CRITICAL_TABLES)


def critical_table(crop: str) -> CriticalTable:
    key = crop.strip().lower().replace(" ", "_").replace("-", "_")
    if key == "cherry":
        key = "sweet_cherry"
    try:
        return CRITICAL_TABLES[key]
    except KeyError:
        raise KeyError(f"no critical temperature table for crop {crop!r}") from None
