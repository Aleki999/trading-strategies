import math

from orb_bot.strategy import direction, size_contracts, true_range


def test_direction_and_doji():
    assert direction(100.0, 101.0) == 1
    assert direction(100.0, 99.0) == -1
    assert direction(100.0, 100.0) == 0


def test_true_range_uses_previous_close():
    assert true_range(110, 100, None) == 10
    assert true_range(110, 100, 90) == 20
    assert true_range(110, 100, 120) == 20


def test_size_risk_cap_binds():
    # equity 25k, 1% risk = $250; stop 10 pts x $5 = $50/contract -> 5; leverage cap 4x: 100k/(1000*5)=20
    assert size_contracts(25_000, 10.0, 1000.0, 5) == 5


def test_size_leverage_cap_binds():
    # stop 1 pt -> risk cap 50 contracts; leverage cap 100k/(5000*5) = 4
    assert size_contracts(25_000, 1.0, 5000.0, 5) == 4
    assert size_contracts(25_000, 1.0, 5002.0, 5) == 3      # floor(3.998)


def test_size_floor_and_skip_below_one():
    assert size_contracts(25_000, 30.0, 5000.0, 5) == 1     # 250/150 = 1.67 -> 1
    assert size_contracts(5_000, 30.0, 5000.0, 5) == 0      # 50/150 < 1 -> skip
    assert size_contracts(0, 1.0, 5000.0, 5) == 0


def test_size_matches_formula():
    eq, sd, px, m = 40_000, 7.25, 5123.5, 5
    assert size_contracts(eq, sd, px, m) == math.floor(min(0.01 * eq / (sd * m), 4 * eq / (px * m)))
