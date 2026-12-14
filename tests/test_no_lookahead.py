"""No look-ahead: on a pure random walk the ORB has no edge, so with exact fills (no slippage,
no commissions) mean R per trade must be statistically indistinguishable from 0.

A strategy that peeks at the future (e.g. decides on a bar before it closes, or sizes the stop
from today's range) shows a clearly positive mean R here. CLAUDE.md: fills exactly at the stop
trigger on bar data created a fake +0.25R/trade edge in the research code; this test guards it.
"""
import math

from orb_bot.backtest import run_backtest
from orb_bot.synthetic import random_walk_bars


def test_random_walk_mean_r_is_zero():
    df = random_walk_bars(days=1500, seed=11, substeps=6)
    res = run_backtest(df, stop_slippage_ticks=0, market_slippage_ticks=0,
                       commission_per_side=0.0, max_daily_loss_pct=0.5)
    r = res.trades["r"].astype(float)
    n = len(r)
    assert n >= 1000, n
    mean, se = r.mean(), r.std(ddof=1) / math.sqrt(n)
    print(f"\nrandom walk: n={n} mean R={mean:+.4f} se={se:.4f} z={mean / se:+.2f}")
    assert abs(mean) < 3 * se, (mean, se)
    assert res.open_orders_after == 0 and res.open_positions_after == 0
