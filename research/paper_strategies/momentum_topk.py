"""Overlapping top-K momentum, long only.

Paper: Foltice & Langer, "Profitable Momentum Trading Strategies for Individual Investors"
(SSRN 2602320 / 2420743).

Rules taken from the paper
--------------------------
* Universe: all stocks, delisted ones included (no survivorship bias); drop any stock whose
  market cap is below $20M on the first day of the holding period.
* Formation: rank stocks by total return (dividends reinvested) over the previous 6 months.
* Portfolio: buy the top K stocks, equally weighted (best results: K = 5 to 8).
* Holding: 12 months, buy at the close, sell at the close 12 months later.
* Overlapping version (section 4): split capital A into t tranches (t = trades per year:
  1, 2, 3, 4, 6 or 12). Each tranche starts 12/t months after the previous one and is
  re-formed every 12 months. Buying power per stock = (A / t) / K  (eq. 4).
* Costs (eq. 1): $10 commission per buy and per sell, half the bid/ask spread on each side
  (0.750% if cap < $215.6M, 0.497% up to $11,365.8M, 0.212% above), SEC fee on sales.
  "Real turnover" (section 3.3): a stock that stays in the tranche pays one $10
  commission and no spread.
* Paper's optimum (Table 6): $5k bi-yearly, $10k-15k tri-yearly, $30k-50k quarterly,
  $100k bi-monthly, $250k+ monthly.

Input data: month-end total-return price index (columns = tickers) and, optionally,
month-end market cap in $ millions. NaN price = not listed that month.

Interpretations (not spelled out in the paper):
* Month-end prices stand in for "close on first trading day of the period".
* A stock that delists while held is assumed to be sold at its last price (0% afterwards).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class MomentumParams:
    top_k: int = 7                 # paper: best between 5 and 8
    formation_months: int = 6
    holding_months: int = 12
    trades_per_year: int = 4       # 1, 2, 3, 4, 6 or 12
    capital: float = 50_000.0
    commission: float = 10.0       # $ per order
    sec_fee_rate: float = 0.00003333  # 0.003333% of sale value (pre-2002 rate used in paper)
    min_mcap_musd: float = 20.0
    real_turnover: bool = True


def half_spread(mcap_musd: float) -> float:
    """Half bid/ask spread by market-cap tier, as assumed in the paper (Bessembinder 2003)."""
    if np.isnan(mcap_musd) or mcap_musd < 215.6:
        return 0.00750
    if mcap_musd <= 11_365.8:
        return 0.00497
    return 0.00212


def rank_winners(prices: pd.DataFrame, mcap: pd.DataFrame | None, i: int, p: MomentumParams) -> list[str]:
    """Top-K tickers by 6-month return ending at row i (uses data up to row i only)."""
    if i - p.formation_months < 0:
        return []
    start, end = prices.iloc[i - p.formation_months], prices.iloc[i]
    ret = (end / start - 1).dropna()  # must be listed at both ends of the formation window
    if mcap is not None:
        cap = mcap.iloc[i].reindex(ret.index)
        ret = ret[cap >= p.min_mcap_musd]
    return ret.sort_values(ascending=False).head(p.top_k).index.tolist()


def backtest(prices: pd.DataFrame, mcap: pd.DataFrame | None = None,
             params: MomentumParams | None = None) -> tuple[pd.Series, pd.DataFrame]:
    """Run the overlapping strategy. Returns (monthly portfolio returns, trade log)."""
    p = params or MomentumParams()
    if 12 % p.trades_per_year:
        raise ValueError("trades_per_year must divide 12 (1, 2, 3, 4, 6, 12)")
    step = 12 // p.trades_per_year
    rets = prices.pct_change(fill_method=None).fillna(0.0)  # delisted -> 0% after last price
    dates = prices.index
    first = p.formation_months

    # Each tranche: dict ticker -> $ value, plus idle cash
    tranches = [{"pos": {}, "cash": p.capital / p.trades_per_year, "next": first + j * step}
                for j in range(p.trades_per_year)]
    equity, log = [], []

    for i in range(first, len(dates)):
        # 1) mark positions to market with this month's return (bought at end of an earlier month)
        if i > first:
            for tr in tranches:
                tr["pos"] = {t: v * (1 + rets.iat[i, rets.columns.get_loc(t)]) for t, v in tr["pos"].items()}

        # 2) re-form any tranche whose date has come (at month-end close i)
        for j, tr in enumerate(tranches):
            if i != tr["next"]:
                continue
            winners = rank_winners(prices, mcap, i, p)
            caps = mcap.iloc[i] if mcap is not None else None
            value = tr["cash"] + sum(tr["pos"].values())
            cost = 0.0
            kept = set(tr["pos"]) & set(winners) if p.real_turnover else set()
            for t, v in tr["pos"].items():          # sell leavers
                if t in kept:
                    continue
                hs = half_spread(caps[t] if caps is not None else np.nan)
                cost += p.commission + v * hs + v * p.sec_fee_rate
            budget = value - cost
            target = budget / len(winners) if winners else 0.0
            for t in winners:                         # buy joiners / adjust stayers
                if t in kept:
                    cost += p.commission              # one order to rebalance, spread waived
                    continue
                hs = half_spread(caps[t] if caps is not None else np.nan)
                cost += p.commission + target * hs
            net = value - cost
            if winners and net > 0:
                tr["pos"] = {t: net / len(winners) for t in winners}
                tr["cash"] = 0.0
            else:
                tr["pos"], tr["cash"] = {}, max(net, 0.0)
            tr["next"] = i + p.holding_months
            log.append({"date": dates[i], "tranche": j, "value_before": value,
                        "costs": cost, "holdings": ",".join(winners)})

        equity.append(sum(tr["cash"] + sum(tr["pos"].values()) for tr in tranches))

    eq = pd.Series(equity, index=dates[first:], name="equity")
    return eq.pct_change().dropna(), pd.DataFrame(log)
