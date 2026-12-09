import math

import pytest

from budline.numeric import (
    NoBracket,
    bisect,
    clamp,
    expand_bracket,
    least_squares,
    linear_interp,
    multiple_regression,
    solve_linear,
)


def test_bisect_sqrt2():
    assert bisect(lambda x: x * x - 2, 0, 2, tol=1e-9) == pytest.approx(math.sqrt(2), abs=1e-8)


def test_bisect_endpoint_root():
    assert bisect(lambda x: x, 0.0, 5.0) == 0.0
    assert bisect(lambda x: x - 5.0, 0.0, 5.0) == 5.0


def test_bisect_unbracketed():
    with pytest.raises(NoBracket):
        bisect(lambda x: x * x + 1, -1, 1)


def test_expand_bracket_low_side():
    lo, hi = expand_bracket(lambda x: x + 23, 0, 10, step=5, limit=-100)
    assert lo <= -23 < hi


def test_expand_bracket_high_side():
    lo, hi = expand_bracket(lambda x: x - 47, 0, 10, step=20, limit=200, grow="hi")
    assert lo < 47 <= hi


def test_expand_bracket_gives_up():
    with pytest.raises(NoBracket):
        expand_bracket(lambda x: 1.0, 0, 1, step=1, limit=-5)


def test_linear_interp():
    xs, ys = [0, 10, 20], [0, 100, 50]
    assert linear_interp(5, xs, ys) == 50
    assert linear_interp(15, xs, ys) == 75
    assert linear_interp(-3, xs, ys) == 0
    assert linear_interp(99, xs, ys) == 50


def test_linear_interp_bad_input():
    with pytest.raises(ValueError):
        linear_interp(1, [1, 2], [1])


def test_least_squares_exact_line():
    fit = least_squares([0, 1, 2, 3], [1, 3, 5, 7])
    assert fit.slope == pytest.approx(2)
    assert fit.intercept == pytest.approx(1)
    assert fit.r2 == pytest.approx(1)
    assert fit.residual_sd == pytest.approx(0, abs=1e-9)
    assert fit.predict(10) == pytest.approx(21)


def test_least_squares_noisy():
    fit = least_squares([0, 1, 2, 3, 4], [0, 1.2, 1.8, 3.3, 3.9])
    assert 0.95 < fit.r2 < 1
    assert fit.n == 5
    assert fit.residual_sd > 0


def test_solve_linear():
    assert solve_linear([[2, 1], [1, 3]], [3, 5]) == pytest.approx([0.8, 1.4])
    assert solve_linear([[0, 1], [1, 0]], [2, 3]) == pytest.approx([3, 2])


def test_solve_linear_singular():
    with pytest.raises(ValueError):
        solve_linear([[1, 2], [2, 4]], [1, 2])
    with pytest.raises(ValueError):
        solve_linear([[1, 2]], [1])


def test_multiple_regression_recovers_plane():
    rows = [(x, z) for x in range(4) for z in range(3)]
    ys = [1.5 + 0.5 * x - 2.0 * z for x, z in rows]
    coef, sd = multiple_regression(rows, ys)
    assert coef == pytest.approx([1.5, 0.5, -2.0])
    assert sd == pytest.approx(0, abs=1e-9)


def test_multiple_regression_needs_enough_rows():
    with pytest.raises(ValueError):
        multiple_regression([(1, 2), (2, 3)], [1, 2])
    with pytest.raises(ValueError):
        multiple_regression([(1, 2)], [1, 2])


def test_least_squares_degenerate():
    with pytest.raises(ValueError):
        least_squares([1, 1, 1], [1, 2, 3])
    with pytest.raises(ValueError):
        least_squares([1], [1])


def test_clamp():
    assert clamp(5, 0, 3) == 3
    assert clamp(-5, 0, 3) == 0
    assert clamp(1.5, 0, 3) == 1.5
