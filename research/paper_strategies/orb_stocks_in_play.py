"""Opening Range Breakout on Stocks in Play (5-minute ORB + Relative Volume).

Paper: Zarattini, Barbon & Aziz (2024), "A Profitable Day Trading Strategy for the U.S. Equity
Market", Swiss Finance Institute RP 24-98 (SSRN 4729284).

Rules taken from the paper
--------------------------
Filters (section 4), using only data known at the time:
  1. today's open > $5
  2. average daily volume over the previous 14 days >= 1,000,000 shares
  3. ATR over the previous 14 days > $0.50
  4. Relative Volume >= 1.0, where RelVol = opening-range volume today /
     mean opening-range volume over the previous 14 days
  5. keep only the top 20 stocks by Relative Volume
Direction: first n-minute candle bullish (close > open) -> long only; bearish -> short only;
           doji (close == open) -> no trade.
Entry:     stop order at the opening-range high (long) or low (short).
Stop loss: 10% of the 14-day ATR from the fill price.
Exit:      stop loss, otherwise at the 4:00 pm close.
Sizing:    lose 1% of equity if stopped out; leverage capped at 4x.
Costs:     $0.0035 per share (IBKR Pro Tiered entry level).
Setting min_rel_volume=0 and top_n=None gives the paper's "base strategy" (all stocks).

Input: regular-hours intraday bars (1-minute recommended), one row per bar, columns
       ticker, ts (tz-aware, America/New_York), open, high, low, close, volume.

Interpretations (not spelled out in the paper):
* The 4x leverage cap is applied as 4x/top_n of equity per position, so 20 full positions
  can never exceed 4x in total.
* If entry and stop are both touched inside the same bar, the stop is assumed hit
  (conservative). 1-minute bars make this rare; 5-minute bars make it common.
* Daily ATR and volume are built from the regular-hours bars you pass in. Feed at least
  ~30 days of history before your test window so the 14-day lookbacks are populated.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class ORBParams:
    or_minutes: int = 5            # paper also tests 15, 30, 60 (5 was by far the best)
    min_price: float = 5.0
    min_avg_volume: float = 1_000_000
    min_atr: float = 0.50
    lookback: int = 14
    min_rel_volume: float = 1.0    # 0 -> base strategy
    top_n: int | None = 20         # None -> trade every stock that passes
    stop_atr_frac: float = 0.10
    risk_per_trade: float = 0.01
    max_leverage: float = 4.0
    commission_per_share: float = 0.0035
    # Not in the paper. Stop orders fill past their trigger in fast markets; backtests that fill
    # exactly at the level are optimistic (on random-walk data this alone shows a fake +0.1-0.2R
    # edge). $0.01-0.02/share per stop fill is a reasonable starting assumption.
    slippage_per_share: float = 0.0
    capital: float = 25_000.0


def _daily_features(bars: pd.DataFrame, p: ORBParams) -> pd.DataFrame:
    """One row per (ticker, date): daily OHLCV, opening-range stats, lagged 14-day features."""
    bars = bars.sort_values(["ticker", "ts"]).copy()
    bars["date"] = bars["ts"].dt.date
    session_open = bars.groupby(["ticker", "date"])["ts"].transform("min")
    bars["in_or"] = bars["ts"] < session_open + pd.Timedelta(minutes=p.or_minutes)

    g = bars.groupby(["ticker", "date"])
    daily = g.agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                  close=("close", "last"), volume=("volume", "sum"))
    orb = bars[bars["in_or"]].groupby(["ticker", "date"]).agg(
        or_open=("open", "first"), or_high=("high", "max"), or_low=("low", "min"),
        or_close=("close", "last"), or_volume=("volume", "sum"))
    d = daily.join(orb).reset_index()

    d = d.sort_values(["ticker", "date"]).reset_index(drop=True)
    by = d.groupby("ticker")
    prev_close = by["close"].shift(1)
    d["tr"] = pd.concat([d["high"] - d["low"], (d["high"] - prev_close).abs(),
                         (d["low"] - prev_close).abs()], axis=1).max(axis=1)

    def lagged_mean(col: str) -> pd.Series:
        # shift(1): only the previous 14 completed days are known at today's open
        return by[col].transform(lambda s: s.rolling(p.lookback).mean().shift(1))

    by = d.groupby("ticker")
    d["atr"] = lagged_mean("tr")
    d["avg_volume"] = lagged_mean("volume")
    d["avg_or_volume"] = lagged_mean("or_volume")
    d["rel_volume"] = d["or_volume"] / d["avg_or_volume"]
    d["direction"] = np.sign(d["or_close"] - d["or_open"]).astype("Int64")
    return d


def select_candidates(feat: pd.DataFrame, p: ORBParams) -> pd.DataFrame:
    """Apply the paper's filters and rank Stocks in Play for each day."""
    ok = ((feat["open"] > p.min_price) & (feat["avg_volume"] >= p.min_avg_volume)
          & (feat["atr"] > p.min_atr) & (feat["rel_volume"] >= p.min_rel_volume)
          & (feat["direction"] != 0) & feat["direction"].notna())
    c = feat[ok].copy()
    if p.top_n:
        c = (c.sort_values(["date", "rel_volume"], ascending=[True, False])
               .groupby("date").head(p.top_n))
    return c


def simulate_trade(o, h, l, c, direction: int, level: float, stop_dist: float):
    """Walk the post-opening-range bars of one stock-day. Returns (entry, exit, reason) or None."""
    entry = stop = None
    for k in range(len(o)):
        if entry is None:
            if direction > 0 and h[k] >= level:
                entry = max(level, o[k])          # gap through the stop order -> fill at open
            elif direction < 0 and l[k] <= level:
                entry = min(level, o[k])
            else:
                continue
            stop = entry - direction * stop_dist
            hit = l[k] <= stop if direction > 0 else h[k] >= stop
            if hit:                                # same-bar stop: conservative
                return entry, stop, "stop_same_bar"
            continue
        if direction > 0:
            if o[k] <= stop:
                return entry, o[k], "stop_gap"
            if l[k] <= stop:
                return entry, stop, "stop"
        else:
            if o[k] >= stop:
                return entry, o[k], "stop_gap"
            if h[k] >= stop:
                return entry, stop, "stop"
    if entry is None:
        return None
    return entry, c[-1], "eod"


def backtest(bars: pd.DataFrame, params: ORBParams | None = None) -> tuple[pd.Series, pd.DataFrame]:
    """Returns (daily strategy returns, trade log with R multiples)."""
    p = params or ORBParams()
    feat = _daily_features(bars, p)
    cand = select_candidates(feat, p)

    bars = bars.sort_values(["ticker", "ts"]).copy()
    bars["date"] = bars["ts"].dt.date
    session_open = bars.groupby(["ticker", "date"])["ts"].transform("min")
    after = bars[bars["ts"] >= session_open + pd.Timedelta(minutes=p.or_minutes)]
    after_groups = {k: v for k, v in after.groupby(["ticker", "date"])}

    trades = []
    for row in cand.itertuples(index=False):
        grp = after_groups.get((row.ticker, row.date))
        if grp is None or grp.empty:
            continue
        direction = int(row.direction)
        level = row.or_high if direction > 0 else row.or_low
        stop_dist = p.stop_atr_frac * row.atr
        res = simulate_trade(grp["open"].to_numpy(), grp["high"].to_numpy(), grp["low"].to_numpy(),
                             grp["close"].to_numpy(), direction, level, stop_dist)
        if res is None:
            continue
        entry, exit_, reason = res
        entry += direction * p.slippage_per_share                 # stop-entry slips against you
        if reason.startswith("stop"):
            exit_ -= direction * p.slippage_per_share             # stop-loss slips against you
        trades.append({"date": row.date, "ticker": row.ticker, "side": direction,
                       "rel_volume": row.rel_volume, "entry": entry, "exit": exit_,
                       "risk_per_share": stop_dist, "exit_reason": reason,
                       "R": direction * (exit_ - entry) / stop_dist})
    trades = pd.DataFrame(trades)

    # Size and compound day by day
    all_days = sorted(feat["date"].unique())
    equity, daily = p.capital, {}
    slots = p.top_n or max(1, cand.groupby("date").size().max() if len(cand) else 1)
    by_day = {d: t for d, t in trades.groupby("date")} if len(trades) else {}
    for d in all_days:
        day_pnl = 0.0
        for t in by_day.get(d, pd.DataFrame()).itertuples(index=False):
            risk_shares = p.risk_per_trade * equity / t.risk_per_share
            lev_shares = (p.max_leverage * equity / slots) / t.entry
            shares = np.floor(min(risk_shares, lev_shares))
            day_pnl += shares * t.side * (t.exit - t.entry) - 2 * shares * p.commission_per_share
        daily[d] = day_pnl / equity if equity > 0 else 0.0
        equity += day_pnl
    rets = pd.Series(daily, name="orb").sort_index()
    rets.index = pd.to_datetime(rets.index)
    # drop warm-up days where no stock could pass the 14-day filters yet
    first_valid = feat.loc[feat["atr"].notna(), "date"].min()
    if pd.notna(first_valid):
        rets = rets[rets.index >= pd.Timestamp(first_valid)]
    return rets, trades
