"""ORB strategy inside Nautilus's BacktestEngine on hand-built bars.

Warm-up: 15 doji days with a 10-point true range -> ATR 10 -> stop distance 1.0.
Trade day: opening range 4998-5002. Bullish -> buy-stop 5002; bearish -> sell-stop 4998.
Size at $25k: min(250 / (1 x 5), 100k / (5002 x 5)) = min(50, 3.998) -> 3 contracts.
"""
from __future__ import annotations

from datetime import date, time

import numpy as np
import pandas as pd
import pytest

from nautilus_trader.model.enums import OrderSide, OrderStatus, OrderType

from helpers import NY, day_bars, warmup
from orb_bot.backtest import run_backtest
from orb_bot.strategy import ORBStrategy

EXACT = dict(stop_slippage_ticks=0, market_slippage_ticks=0, commission_per_side=0.0)


def rising(n=300, start=5001.0, step=0.25, cap=5012.0):
    return list(np.minimum(start + step * np.arange(1, n + 1), cap))


def falling(n=300, start=4999.0, step=0.25, floor=4988.0):
    return list(np.maximum(start - step * np.arange(1, n + 1), floor))


def build(trade_day_bars, start=date(2024, 1, 2), n=15, day_range=10.0):
    w, day = warmup(start, n, day_range=day_range)
    return pd.concat([w, trade_day_bars(day)]), day


def entries(res):
    return [o for o in res.orders if o.order_type == OrderType.STOP_MARKET and not o.is_reduce_only]


def stops(res):
    return [o for o in res.orders if o.order_type == OrderType.STOP_MARKET and o.is_reduce_only]


def ny(ts_ns):
    return pd.Timestamp(ts_ns, unit="ns", tz="UTC").tz_convert(NY)


# ---------------------------------------------------------------- opening range / direction
def test_bullish_entry_stop_and_flatten():
    df, day = build(lambda d: day_bars(d, 5000, or_shape="bull", after=rising()))
    res = run_backtest(df, **EXACT)
    (e,) = entries(res)
    assert e.side == OrderSide.BUY and float(e.trigger_price) == 5002.0
    assert float(e.quantity) == 3
    assert ny(e.ts_init).time() == time(9, 35)              # decided at the OR close, not before
    (s,) = stops(res)
    assert s.side == OrderSide.SELL and s.is_reduce_only
    assert float(s.trigger_price) == 5002.0 - 1.0           # 10% of ATR(10) below the fill
    assert s.status == OrderStatus.CANCELED                  # cancelled at flatten
    (t,) = res.strategy.trades
    assert t.exit_reason == "flatten time" and t.exit_px > t.entry_px
    pos = res.positions[0]
    assert ny(pos.ts_closed).time() <= time(16, 0) and ny(pos.ts_closed).date() == day
    assert res.open_orders_after == 0 and res.open_positions_after == 0


def test_bearish_entry_sell_stop_at_range_low():
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bear", after=falling()))
    res = run_backtest(df, **EXACT)
    (e,) = entries(res)
    assert e.side == OrderSide.SELL and float(e.trigger_price) == 4998.0
    (s,) = stops(res)
    assert s.side == OrderSide.BUY and float(s.trigger_price) == 4999.0 and s.is_reduce_only
    assert res.open_orders_after == 0 and res.open_positions_after == 0


def test_doji_no_trade():
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="doji", after=rising()))
    res = run_backtest(df, **EXACT)
    assert not res.orders


def test_no_trade_before_lookback_is_full():
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=rising()), n=10)
    assert not run_backtest(df, **EXACT).orders


def test_protective_stop_exit():
    # Fills at 5002 then falls through the 5001 stop.
    path = [5002.5, 5003.0, 5002.0, 5001.0, 5000.0] + [4999.0] * 200
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=path))
    res = run_backtest(df, **EXACT)
    (t,) = res.strategy.trades
    assert t.exit_reason == "" and t.exit_px == 5001.0 and t.r_multiple == pytest.approx(-1.0)
    assert res.open_orders_after == 0 and res.open_positions_after == 0


def test_one_entry_per_day():
    path = [5003.0, 5001.0, 5000.0, 5003.0, 5004.0] + [5004.0] * 200   # stopped, then re-breaks
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=path))
    res = run_backtest(df, **EXACT)
    assert len(entries(res)) == 1 and len(res.strategy.trades) == 1


def test_slippage_one_tick_on_stops_none_on_market_exit():
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=rising()))
    res = run_backtest(df, stop_slippage_ticks=1, market_slippage_ticks=0, commission_per_side=0.62)
    (t,) = res.strategy.trades
    assert t.entry_px == 5002.25                              # 1 tick worse than the trigger
    exact = run_backtest(df, **EXACT).strategy.trades[0]
    assert t.exit_px == exact.exit_px                         # market exit not slipped
    assert t.pnl == pytest.approx(exact.pnl - 3 * 0.25 * 5 - 2 * 3 * 0.62)


# ---------------------------------------------------------------- sizing via the engine
def test_size_risk_cap_and_skip_small_account():
    # ATR 100 -> stop 10; price 1000: risk cap 250/50 = 5, leverage cap 100k/5000 = 20
    w, day = warmup(date(2024, 1, 2), 15, base=1000.0, day_range=100.0)
    df = pd.concat([w, day_bars(day, 1000, or_shape="bull", after=rising(start=1001, cap=1030))])
    res = run_backtest(df, **EXACT)
    assert float(entries(res)[0].quantity) == 5
    small = run_backtest(df, starting_equity=4_000, **EXACT)  # 40/50 < 1 contract -> skip
    assert not small.orders


def test_max_contracts_per_order_cap():
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=rising()))
    res = run_backtest(df, max_order_qty=2, **EXACT)
    assert float(entries(res)[0].quantity) == 2


# ---------------------------------------------------------------- risk guard paths
def test_daily_loss_halt_flattens_and_halts():
    # ATR 30 -> stop 3 (at 4999). Limit 0.01% of $25k = $2.50. Long 3 @ 5002, price sits at
    # 5001.5, above the stop: unrealized -$7.50 breaches while the position is open.
    path = [5003.0, 5002.5, 5002.0] + [5001.5] * 300
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=path), day_range=30.0)
    res = run_backtest(df, max_daily_loss_pct=0.0001, **EXACT)
    rules = [b.rule for b in res.strategy.breaches]
    assert "max_daily_loss" in rules
    assert res.strategy.guard.halted_reason == "max daily loss"
    assert res.open_orders_after == 0 and res.open_positions_after == 0
    (t,) = res.strategy.trades
    assert t.exit_reason == "max_daily_loss"


def test_daily_loss_halt_resets_next_session():
    def two_days(d):
        path = [5003.0, 5002.5] + [5001.25] * 200
        first = day_bars(d, 5000, or_shape="bull", after=path)
        nxt = pd.Timestamp(d) + pd.offsets.BDay(1)
        return pd.concat([first, day_bars(nxt.date(), 5000, or_shape="bull", after=rising())])
    df, _ = build(two_days)
    res = run_backtest(df, max_daily_loss_pct=0.0005, **EXACT)
    assert len(entries(res)) == 2                             # trades again the next day


def test_kill_switch_blocks_entries(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "HALT").write_text("stop")
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=rising()))
    res = run_backtest(df, **EXACT)
    assert not entries(res)


def test_kill_switch_env_flattens_open_position(monkeypatch):
    class KillAfterFill(ORBStrategy):
        def on_order_filled(self, event):
            super().on_order_filled(event)
            if event.client_order_id == self.entry_order_id:
                monkeypatch.setenv("ORB_HALT", "1")
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=rising()))
    res = run_backtest(df, strategy_cls=KillAfterFill, **EXACT)
    assert "kill_switch" in [b.rule for b in res.strategy.breaches]
    (t,) = res.strategy.trades
    assert t.exit_reason == "kill_switch"
    assert res.open_orders_after == 0 and res.open_positions_after == 0


def test_stop_not_accepted_flattens():
    class NoStop(ORBStrategy):
        def _submit_protective_stop(self, fill, qty):    # simulate a stop that never arrives
            pass
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=rising()))
    res = run_backtest(df, strategy_cls=NoStop, **EXACT)
    assert "stop_not_accepted" in [b.rule for b in res.strategy.breaches]
    (t,) = res.strategy.trades
    assert t.exit_reason == "stop_not_accepted"
    pos = res.positions[0]
    assert (pos.ts_closed - pos.ts_opened) <= 2 * 60 * 1_000_000_000   # within ~1 bar
    assert res.open_positions_after == 0


def test_hard_time_stop_without_bars():
    # Data stops at 14:00 with a position open; the 15:59 time alert must flatten it.
    df, day = build(lambda d: day_bars(d, 5000, or_shape="bull", after=rising()))
    cut = pd.Timestamp(f"{day} 14:00", tz=NY).tz_convert("UTC")
    tail = df[df.index > pd.Timestamp(f"{day} 23:59", tz=NY).tz_convert("UTC")]
    df = pd.concat([df[df.index <= cut], tail])
    nxt = (pd.Timestamp(day) + pd.offsets.BDay(1)).date()
    df = pd.concat([df, day_bars(nxt, 5012, or_shape="doji")])
    res = run_backtest(df, **EXACT)
    (t,) = res.strategy.trades
    assert t.exit_reason.startswith("hard time stop") or t.exit_reason == "flatten time"
    pos = res.positions[0]
    assert ny(pos.ts_closed).date() == day                     # not held overnight
    assert res.open_orders_after == 0 and res.open_positions_after == 0


# ---------------------------------------------------------------- calendar
def test_dst_transition_day():
    # US DST starts Sunday 2024-03-10: 09:30 ET is 14:30 UTC before, 13:30 UTC after.
    w, _ = warmup(date(2024, 2, 16), 15)
    day = date(2024, 3, 11)
    assert w.index[-1] < pd.Timestamp(f"{day}", tz=NY)
    df = pd.concat([w, day_bars(day, 5000, or_shape="bull", after=rising())])
    res = run_backtest(df, **EXACT)
    (e,) = entries(res)
    assert pd.Timestamp(e.ts_init, unit="ns", tz="UTC") == pd.Timestamp("2024-03-11 13:35", tz="UTC")
    pos = res.positions[0]
    assert pd.Timestamp(pos.ts_closed, unit="ns", tz="UTC") == pd.Timestamp("2024-03-11 19:59", tz="UTC")
    assert ny(pos.ts_closed).time() == time(15, 59)


def test_early_close_flattens_15_minutes_before():
    w, _ = warmup(date(2024, 11, 5), 15)
    day = date(2024, 11, 29)                                  # 13:15 ET close
    df = pd.concat([w[w.index < pd.Timestamp(day, tz=NY)],
                    day_bars(day, 5000, or_shape="bull", after=rising())])
    res = run_backtest(df, **EXACT)
    pos = res.positions[0]
    assert ny(pos.ts_closed).time() == time(13, 0)


def test_skip_day_without_open_bar():
    df, _ = build(lambda d: day_bars(d, 5000, or_shape="bull", after=rising(), start_time="09:31"))
    assert not run_backtest(df, **EXACT).orders


def test_holiday_bars_ignored():
    w, _ = warmup(date(2024, 6, 3), 15)
    hol = day_bars(date(2024, 7, 4), 5000, or_shape="bull", after=rising())
    df = pd.concat([w[w.index < pd.Timestamp("2024-07-04", tz=NY)], hol])
    assert not run_backtest(df, **EXACT).orders
