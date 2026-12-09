from datetime import date, timedelta

import pytest

from budline.phenology import (
    CriticalTable,
    StageThreshold,
    TableRegistry,
    critical_table,
    default_registry,
    known_crops,
)
from budline.phenology.degree_days import (
    APPLE_RED_DELICIOUS_F,
    DailyExtremes,
    DegreeDayModel,
    Method,
    StageMilestone,
    fahrenheit_milestones,
    simple_average,
    single_sine,
    stage_from_gdd,
)
from budline.phenology.estimate import apple_model


def test_known_crops_listed():
    assert known_crops() == ["apple", "peach", "pear", "sweet_cherry"]


@pytest.mark.parametrize(
    ("alias", "crop"),
    [("Apple", "apple"), (" apple ", "apple"), ("sweet-cherry", "sweet_cherry"), ("cherry", "sweet_cherry"),
     ("Sweet Cherry", "sweet_cherry"), ("Nectarine", "peach")],
)
def test_crop_aliases(alias, crop):
    assert critical_table(alias).crop == crop


def _honeycrisp():
    return CriticalTable(
        "apple",
        "grower bud cuttings",
        (StageThreshold("silver_tip", "Silver tip", -8.0, -15.0), StageThreshold("green_tip", "Green tip", -6, -10)),
    )


def test_variety_override_and_fallback():
    reg = default_registry()
    reg.register(_honeycrisp(), variety="Honeycrisp")
    assert reg.lookup("apple", "honeycrisp").source == "grower bud cuttings"
    assert reg.lookup("apple", "Gala").source != "grower bud cuttings"
    assert reg.lookup("apple").source != "grower bud cuttings"
    assert reg.varieties("Apple") == ["honeycrisp"]


def test_variety_needs_crop_first():
    reg = TableRegistry()
    with pytest.raises(KeyError):
        reg.register(_honeycrisp(), variety="honeycrisp")


def test_registries_are_independent():
    reg = default_registry()
    reg.register(_honeycrisp(), variety="honeycrisp")
    assert default_registry().varieties("apple") == []


def test_unknown_crop():
    with pytest.raises(KeyError):
        critical_table("durian")


def test_apple_full_bloom_values():
    st = critical_table("apple").stage("full_bloom")
    assert st.t10_c == pytest.approx(-2.22, abs=0.01)
    assert st.t90_c == pytest.approx(-3.89, abs=0.01)


def test_thresholds_get_warmer_through_season():
    for crop in known_crops():
        table = critical_table(crop)
        t10s = [s.t10_c for s in table]
        assert t10s == sorted(t10s), crop


def test_stage_navigation():
    table = critical_table("pear")
    assert table.position("tight_cluster") == 2
    assert table.next_stage("tight_cluster").code == "first_white"
    assert table.next_stage("post_bloom") is None
    with pytest.raises(KeyError):
        table.stage("nope")


def test_interpolate_halfway():
    table = critical_table("apple")
    mid = table.interpolate("green_tip", 0.5)
    a, b = table.stage("green_tip"), table.stage("half_inch_green")
    assert mid.t10_c == pytest.approx((a.t10_c + b.t10_c) / 2)
    assert mid.code == "green_tip"


def test_interpolate_last_stage_is_identity():
    table = critical_table("apple")
    assert table.interpolate("post_bloom", 0.7) == table.stage("post_bloom")


def test_interpolate_rejects_bad_progress():
    with pytest.raises(ValueError):
        critical_table("apple").interpolate("green_tip", 1.5)


def test_threshold_validation():
    with pytest.raises(ValueError):
        StageThreshold("x", "X", t10_c=-5, t90_c=-2)


def test_duplicate_stage_codes_rejected():
    s = StageThreshold("a", "A", -2, -4)
    with pytest.raises(ValueError):
        CriticalTable("odd", "test", (s, s))


def test_kill_fraction_anchors_and_monotonic():
    st = critical_table("apple").stage("tight_cluster")
    assert st.kill_fraction(st.t10_c) == pytest.approx(0.10)
    assert st.kill_fraction(st.t90_c) == pytest.approx(0.90)
    assert st.kill_fraction(st.t50_c) == pytest.approx(0.5)
    temps = [st.t10_c + 3 - i * 0.25 for i in range(60)]
    fracs = [st.kill_fraction(t) for t in temps]
    assert fracs == sorted(fracs)
    assert 0.0 < fracs[0] < 0.05
    assert 0.95 < fracs[-1] <= 1.0


def test_kill_fraction_extremes_do_not_overflow():
    st = critical_table("apple").stage("full_bloom")
    assert st.kill_fraction(40.0) == 0.0
    assert st.kill_fraction(-60.0) == pytest.approx(1.0)


def test_degenerate_threshold_is_a_step():
    st = StageThreshold("x", "X", -2.0, -2.0)
    assert st.kill_fraction(-1.0) == 0.0
    assert st.kill_fraction(-2.5) == 1.0
    assert st.temp_for_kill(0.5) == -2.0


@pytest.mark.parametrize("fraction", [0.1, 0.25, 0.5, 0.9])
def test_temp_for_kill_inverts(fraction):
    st = critical_table("peach").stage("first_bloom")
    assert st.kill_fraction(st.temp_for_kill(fraction)) == pytest.approx(fraction)


def test_temp_for_kill_bounds():
    st = critical_table("peach").stage("first_bloom")
    with pytest.raises(ValueError):
        st.temp_for_kill(1.0)


def test_simple_average_degree_days():
    assert simple_average(2, 18, 4.5) == pytest.approx(5.5)
    assert simple_average(-5, 3, 4.5) == 0.0
    assert simple_average(10, 40, 10, upper=30) == pytest.approx(10.0)


def test_single_sine_matches_average_when_above_base():
    assert single_sine(6, 16, 4) == pytest.approx(simple_average(6, 16, 4))


def test_single_sine_partial_day():
    dd = single_sine(0, 12, 4.5)
    assert dd > simple_average(0, 12, 4.5)
    assert dd < 12 - 4.5
    assert single_sine(-3, 4, 4.5) == 0.0


def test_single_sine_upper_cutoff_reduces():
    assert single_sine(15, 38, 10, upper=31) < single_sine(15, 38, 10)


def _season(start: date, n: int, tmin: float, tmax: float) -> list[DailyExtremes]:
    return [DailyExtremes(start + timedelta(days=i), tmin, tmax) for i in range(n)]


def test_accumulate_respects_biofix():
    days = _season(date(2025, 2, 25), 10, 2, 14)
    model = DegreeDayModel(base_c=4.4, biofix=date(2025, 3, 1))
    acc = model.accumulate(days)
    assert acc[0][0] == date(2025, 3, 1)
    assert len(acc) == 6
    assert model.total(days) == acc[-1][1]


def test_accumulate_rejects_duplicates():
    d = DailyExtremes(date(2025, 3, 1), 0, 10)
    with pytest.raises(ValueError):
        DegreeDayModel(4.4).accumulate([d, d])


def test_unknown_method():
    with pytest.raises(ValueError):
        DegreeDayModel(4.4, method="triangle").daily(0, 10)


def test_daily_extremes_validation():
    with pytest.raises(ValueError):
        DailyExtremes(date(2025, 3, 1), 10, 2)


def test_stage_from_gdd():
    ms = fahrenheit_milestones(APPLE_RED_DELICIOUS_F)
    early = stage_from_gdd(ms, 0)
    assert (early.stage, early.progress, early.dormant) == ("silver_tip", 0.0, True)
    mid = stage_from_gdd(ms, (ms[1].gdd + ms[2].gdd) / 2)
    assert mid.stage == "green_tip"
    assert mid.progress == pytest.approx(0.5)
    assert not mid.dormant
    late = stage_from_gdd(ms, 9999)
    assert (late.stage, late.progress) == ("post_bloom", 0.0)


def test_gdd_to_next():
    ms = fahrenheit_milestones(APPLE_RED_DELICIOUS_F)
    est = stage_from_gdd(ms, ms[3].gdd + 1)
    assert est.gdd_to_next(ms) == pytest.approx(ms[4].gdd - ms[3].gdd - 1)
    assert stage_from_gdd(ms, 9999).gdd_to_next(ms) is None


def test_stage_from_gdd_requires_input():
    with pytest.raises(ValueError):
        stage_from_gdd([], 10)


def test_milestones_order_independent():
    ms = [StageMilestone("b", 20), StageMilestone("a", 10)]
    est = stage_from_gdd(ms, 15)
    assert (est.stage, est.progress) == ("a", 0.5)


def test_method_enum_accepts_strings():
    assert DegreeDayModel(4.4, method="average").method is Method.AVERAGE


def test_upper_threshold_must_exceed_base():
    with pytest.raises(ValueError):
        DegreeDayModel(10, upper_c=5)


def test_apple_model_reaches_bloom_in_warm_spring():
    days = _season(date(2025, 3, 1), 60, 3, 19)
    est = apple_model(2025).estimate(days)
    assert est.stage in {"full_bloom", "post_bloom", "first_bloom"}
    cold = apple_model(2025).estimate(_season(date(2025, 1, 1), 30, -8, 2))
    assert cold.dormant
