from __future__ import annotations

import math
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

    @property
    def t50_c(self) -> float:
        return (self.t10_c + self.t90_c) / 2.0

    def kill_fraction(self, temp_c: float) -> float:
        """Fraction of buds expected dead after 30 minutes at temp_c.

        A logistic pinned to the published T10 and T90 points. The linear
        version this replaced gave flat zero a degree above T10, which made the
        damage estimates jumpy on marginal nights.
        """
        span = self.t10_c - self.t90_c
        if span <= 0:
            return 1.0 if temp_c <= self.t10_c else 0.0
        k = 2.0 * math.log(9.0) / span
        z = k * (temp_c - self.t50_c)
        if z > 60:
            return 0.0
        return 1.0 / (1.0 + math.exp(z))

    def temp_for_kill(self, fraction: float) -> float:
        if not 0.0 < fraction < 1.0:
            raise ValueError("fraction must be strictly between 0 and 1")
        span = self.t10_c - self.t90_c
        if span <= 0:
            return self.t10_c
        k = 2.0 * math.log(9.0) / span
        return self.t50_c + math.log(1.0 / fraction - 1.0) / k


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

def crop_key(name: str) -> str:
    return name.strip().lower().replace(" ", "_").replace("-", "_")


class TableRegistry:
    """Critical temperature tables by crop, with optional per-variety overrides.

    Growers with their own bud-cutting data register a variety table; lookups
    fall back to the crop table when a variety has none.
    """

    def __init__(self, tables: Iterable[CriticalTable] = ()) -> None:
        self._crops: dict[str, CriticalTable] = {}
        self._varieties: dict[tuple[str, str], CriticalTable] = {}
        self._aliases: dict[str, str] = {}
        for t in tables:
            self.register(t)

    def register(self, table: CriticalTable, variety: str | None = None) -> None:
        crop = crop_key(table.crop)
        if variety is None:
            self._crops[crop] = table
        else:
            if crop not in self._crops:
                raise KeyError(f"register the {crop} crop table before its varieties")
            self._varieties[(crop, crop_key(variety))] = table

    def alias(self, name: str, crop: str) -> None:
        self._aliases[crop_key(name)] = crop_key(crop)

    def crops(self) -> list[str]:
        return sorted(self._crops)

    def varieties(self, crop: str) -> list[str]:
        key = self._resolve(crop)
        return sorted(v for c, v in self._varieties if c == key)

    def lookup(self, crop: str, variety: str | None = None) -> CriticalTable:
        key = self._resolve(crop)
        if variety is not None:
            hit = self._varieties.get((key, crop_key(variety)))
            if hit is not None:
                return hit
        try:
            return self._crops[key]
        except KeyError:
            raise KeyError(f"no critical temperature table for crop {crop!r}") from None

    def require_stage(self, crop: str, variety: str | None, stage: str) -> CriticalTable:
        """The table for a crop, after checking the stage is one of its own. ValueError lists the valid ones."""
        table = self.lookup(crop, variety)
        try:
            table.stage(stage)
        except KeyError:
            valid = ", ".join(s.code for s in table)
            raise ValueError(f"{stage!r} is not a {crop} stage; expected one of {valid}") from None
        return table

    def _resolve(self, crop: str) -> str:
        key = crop_key(crop)
        return self._aliases.get(key, key)


def default_registry() -> TableRegistry:
    reg = TableRegistry([APPLE, PEAR, SWEET_CHERRY, PEACH])
    reg.alias("cherry", "sweet_cherry")
    reg.alias("nectarine", "peach")
    return reg


DEFAULT_TABLES = default_registry()


def known_crops() -> list[str]:
    return DEFAULT_TABLES.crops()


def critical_table(crop: str, variety: str | None = None) -> CriticalTable:
    return DEFAULT_TABLES.lookup(crop, variety)
