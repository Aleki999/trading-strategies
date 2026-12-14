"""A selection of strategies from Kakushadze & Serur, "151 Trading Strategies" (SSRN 3247865).

The book is a catalogue of formulas, not a single strategy, so this file codes the ones that
fit what you can actually trade: CME futures (section 10) and stocks / ETFs (section 3).
Equation numbers refer to the book.

Every function returns a DataFrame of target weights (rows = dates, columns = instruments),
computed from data up to and including that row. `backtest_weights` then lags the weights by
one bar, so a signal formed on today's close is traded over the next period (no look-ahead).

Implemented
-----------
3.1   price_momentum         cross-sectional winners minus losers, 12-1 month   (eqs. 266-273)
3.8   pairs_trading          short the rich leg, buy the cheap leg               (eqs. 283-291)
3.11  single_moving_average  long above MA, short below                          (eq. 321)
3.12  two_moving_averages    fast/slow cross, optional 2% stop vs prior close    (eqs. 322-323)
3.13  three_moving_averages  T1 < T2 < T3 alignment filter                       (eq. 324)
3.14  support_resistance     pivot-point levels from yesterday's H/L/C           (eqs. 325-328)
3.15  donchian_channel       buy the floor, sell the ceiling (mean reversion)    (eqs. 329-331)
10.3  futures_contrarian     buy last week's losers vs the equal-weight index    (eqs. 469-473)
10.4  futures_trend          sign(return) / volatility, optional tanh smoothing  (eqs. 474-477)
"""
from __future__ import annotations

import numpy as np
import pandas as pd


# ----------------------------------------------------------------------------- backtester
def backtest_weights(weights: pd.DataFrame, prices: pd.DataFrame, cost_bps: float = 1.0) -> pd.Series:
    """Portfolio returns from target weights. Weights at t earn the return from t to t+1.

    cost_bps is charged on turnover (sum of |weight changes|), e.g. 1 bp for liquid CME futures.
    Weights are fractions of capital; sum(|w|) = 1 means 1x gross exposure.
    """
    rets = prices.pct_change(fill_method=None).fillna(0.0)
    w = weights.reindex(rets.index).ffill().fillna(0.0)
    held = w.shift(1).fillna(0.0)
    turnover = w.diff().abs().sum(axis=1).fillna(w.abs().sum(axis=1))
    pnl = (held * rets).sum(axis=1) - turnover.shift(1).fillna(0.0) * cost_bps / 1e4
    return pnl.iloc[1:]


def _normalize_gross(w: pd.DataFrame) -> pd.DataFrame:
    """Scale each row so sum(|w_i|) = 1 (the book's normalization, eqs. 471 and 476)."""
    gross = w.abs().sum(axis=1).replace(0, np.nan)
    return w.div(gross, axis=0).fillna(0.0)


def _hold_between(rebalanced: pd.DataFrame, index: pd.Index) -> pd.DataFrame:
    """Keep weights fixed between rebalance dates."""
    return rebalanced.reindex(index).ffill().fillna(0.0)


# ----------------------------------------------------------------------------- 10.4 trend
def futures_trend(prices: pd.DataFrame, lookback: int = 252, vol_lookback: int = 63,
                  rebalance: str = "ME", smooth: bool = True, dollar_neutral: bool = False) -> pd.DataFrame:
    """Time-series trend following (eqs. 474-477; Moskowitz, Ooi & Pedersen 2012).

    w_i = gamma * eta_i / sigma_i, eta_i = sign(R_i) or tanh(R_i / kappa) when smooth=True,
    kappa = cross-sectional std of R (the book's fix for signals flipping on tiny moves).
    """
    daily = prices.pct_change(fill_method=None)
    R = prices / prices.shift(lookback) - 1
    sigma = daily.rolling(vol_lookback).std() * np.sqrt(252)
    if smooth:
        kappa = R.std(axis=1).replace(0, np.nan)
        eta = np.tanh(R.div(kappa, axis=0))
    else:
        eta = np.sign(R)
    raw = eta / sigma
    if dollar_neutral:                                   # eq. 477
        raw = raw.sub(raw.mean(axis=1), axis=0)
    w = _normalize_gross(raw.replace([np.inf, -np.inf], np.nan).fillna(0.0))
    rebal_dates = w.resample(rebalance).last().index
    rebal_dates = w.index[w.index.searchsorted(rebal_dates, side="right") - 1]
    return _hold_between(w.loc[rebal_dates], w.index)


# ----------------------------------------------------------------------------- 10.3 contrarian
def futures_contrarian(prices: pd.DataFrame, volume: pd.DataFrame | None = None,
                       open_interest: pd.DataFrame | None = None, vol_lookback: int = 63,
                       vol_scale: bool = True) -> pd.DataFrame:
    """Weekly cross-sectional mean reversion (eqs. 469-471), optional activity filter (472-473).

    w_i = -gamma (R_i - R_m) over the last week, suppressed by 1/sigma_i, rebalanced weekly.
    With volume and open interest: keep the upper half by volume change and, of those,
    the lower half by open-interest change (the book's section 10.3.1).
    """
    weekly_px = prices.resample("W-FRI").last()
    R = weekly_px.pct_change(fill_method=None)
    sigma = prices.pct_change(fill_method=None).rolling(vol_lookback).std().resample("W-FRI").last()
    raw = -(R.sub(R.mean(axis=1), axis=0))
    if vol_scale:
        raw = raw / sigma
    if volume is not None and open_interest is not None:
        v = np.log(volume.resample("W-FRI").sum() / volume.resample("W-FRI").sum().shift(1))
        u = np.log(open_interest.resample("W-FRI").last() / open_interest.resample("W-FRI").last().shift(1))
        keep = v.ge(v.median(axis=1), axis=0)
        u_kept = u.where(keep)
        keep &= u_kept.le(u_kept.median(axis=1), axis=0)
        raw = raw.where(keep)
        raw = raw.sub(raw.mean(axis=1), axis=0)          # stay dollar-neutral on the subset
    w = _normalize_gross(raw.replace([np.inf, -np.inf], np.nan).fillna(0.0))
    # map Friday labels back onto the last actual trading day of each week
    idx = prices.index[prices.index.searchsorted(w.index, side="right") - 1]
    w.index = idx
    w = w[~w.index.duplicated(keep="last")]
    return _hold_between(w, prices.index)


# ----------------------------------------------------------------------------- 3.1 momentum
def price_momentum(prices: pd.DataFrame, formation: int = 12, skip: int = 1, quantile: float = 0.1,
                   long_only: bool = False, inverse_vol: bool = False) -> pd.DataFrame:
    """Cross-sectional momentum on month-end prices (eqs. 266-273).

    Rank by cumulative return from t-(S+T) to t-S (default 12-1). Long the top decile, and short
    the bottom decile unless long_only. Equal weights, or 1/sigma weights if inverse_vol.
    """
    cum = prices.shift(skip) / prices.shift(skip + formation) - 1
    sigma = prices.pct_change(fill_method=None).rolling(formation).std()
    w = pd.DataFrame(0.0, index=prices.index, columns=prices.columns)
    for t in prices.index:
        r = cum.loc[t].dropna()
        if len(r) < 10:
            continue
        n = max(1, int(len(r) * quantile))
        top, bot = r.nlargest(n).index, r.nsmallest(n).index
        scale = (1 / sigma.loc[t]) if inverse_vol else pd.Series(1.0, index=prices.columns)
        w.loc[t, top] = scale[top]
        if not long_only:
            w.loc[t, bot] = -scale[bot]
    if long_only:
        return w.div(w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    # dollar neutral: longs sum to +0.5, shorts to -0.5 (eqs. 272-273)
    longs = w.clip(lower=0)
    shorts = w.clip(upper=0)
    longs = longs.div(longs.sum(axis=1).replace(0, np.nan), axis=0) * 0.5
    shorts = shorts.div(-shorts.sum(axis=1).replace(0, np.nan), axis=0) * 0.5
    return (longs + shorts).fillna(0.0)


# ----------------------------------------------------------------------------- 3.8 pairs
def pairs_trading(price_a: pd.Series, price_b: pd.Series, lookback: int = 20,
                  entry_z: float = 2.0, exit_z: float = 0.5) -> pd.DataFrame:
    """Pairs trading (eqs. 283-291), dollar neutral.

    The book defines rich/cheap by demeaned log returns over [t1, t2]. It gives no entry
    threshold, so this adds a common one: trade only when the return gap is more than
    entry_z standard deviations from normal, and exit inside exit_z.
    """
    ra = np.log(price_a / price_a.shift(lookback))
    rb = np.log(price_b / price_b.shift(lookback))
    gap = ra - rb                                       # = 2 * demeaned return of A
    z = (gap - gap.rolling(250).mean()) / gap.rolling(250).std()
    pos = pd.Series(0.0, index=price_a.index)
    state = 0.0
    for t, zt in z.items():
        if np.isnan(zt):
            pos[t] = 0.0
            continue
        if state == 0 and zt > entry_z:
            state = -1.0                                # A rich: short A, long B
        elif state == 0 and zt < -entry_z:
            state = 1.0                                 # A cheap: long A, short B
        elif state != 0 and abs(zt) < exit_z:
            state = 0.0
        pos[t] = state
    return pd.DataFrame({price_a.name or "A": 0.5 * pos, price_b.name or "B": -0.5 * pos})


# ----------------------------------------------------------------------------- 3.11-3.15 rules
def single_moving_average(prices: pd.DataFrame, T: int = 50, long_only: bool = False) -> pd.DataFrame:
    """Eq. 321: long if P > MA(T), short (or flat) if P < MA(T)."""
    ma = prices.rolling(T).mean()
    sig = np.sign(prices - ma).where(ma.notna(), 0.0)
    if long_only:
        sig = sig.clip(lower=0)
    return _normalize_gross(sig)


def two_moving_averages(prices: pd.DataFrame, fast: int = 10, slow: int = 30,
                        stop_pct: float | None = 0.02, long_only: bool = False) -> pd.DataFrame:
    """Eqs. 322-323: long if MA(fast) > MA(slow), short if below.

    Optional stop: liquidate a long if P falls more than stop_pct below the previous close
    (and the mirror for shorts); re-enter only on a fresh crossover.
    """
    f, s = prices.rolling(fast).mean(), prices.rolling(slow).mean()
    base = np.sign(f - s).where(s.notna(), 0.0)
    if long_only:
        base = base.clip(lower=0)
    if stop_pct is None:
        return _normalize_gross(base)
    out = base.copy()
    for col in prices:
        pos, prev_sig = 0.0, 0.0
        px, sig = prices[col].to_numpy(), base[col].to_numpy()
        res = np.zeros(len(px))
        for k in range(1, len(px)):
            if sig[k] != prev_sig:                      # new crossover -> take the signal
                pos = sig[k]
            elif pos > 0 and px[k] < (1 - stop_pct) * px[k - 1]:
                pos = 0.0
            elif pos < 0 and px[k] > (1 + stop_pct) * px[k - 1]:
                pos = 0.0
            prev_sig = sig[k]
            res[k] = pos
        out[col] = res
    return _normalize_gross(out)


def three_moving_averages(prices: pd.DataFrame, t1: int = 3, t2: int = 10, t3: int = 21) -> pd.DataFrame:
    """Eq. 324: enter when MA1 > MA2 > MA3 (long) or MA1 < MA2 < MA3 (short);
    exit a long when MA1 <= MA2, a short when MA1 >= MA2."""
    m1, m2, m3 = (prices.rolling(t).mean() for t in (t1, t2, t3))
    out = pd.DataFrame(0.0, index=prices.index, columns=prices.columns)
    for col in prices:
        pos = 0.0
        a, b, c = m1[col].to_numpy(), m2[col].to_numpy(), m3[col].to_numpy()
        res = np.zeros(len(a))
        for k in range(len(a)):
            if np.isnan(c[k]):
                continue
            if pos == 0:
                pos = 1.0 if a[k] > b[k] > c[k] else (-1.0 if a[k] < b[k] < c[k] else 0.0)
            elif pos > 0 and a[k] <= b[k]:
                pos = 0.0
            elif pos < 0 and a[k] >= b[k]:
                pos = 0.0
            res[k] = pos
        out[col] = res
    return _normalize_gross(out)


def support_resistance(high: pd.DataFrame, low: pd.DataFrame, close: pd.DataFrame) -> pd.DataFrame:
    """Eqs. 325-328 with daily bars: pivot C from yesterday's H/L/C; long above C until R,
    short below C until S. Evaluated on today's close."""
    ph, pl, pc = high.shift(1), low.shift(1), close.shift(1)
    C = (ph + pl + pc) / 3
    R, S = 2 * C - pl, 2 * C - ph
    sig = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    sig[(close > C) & (close < R)] = 1.0
    sig[(close < C) & (close > S)] = -1.0
    return _normalize_gross(sig)


def donchian_channel(prices: pd.DataFrame, T: int = 20) -> pd.DataFrame:
    """Eqs. 329-331 (the book's mean-reversion reading): buy at the T-day floor,
    sell at the T-day ceiling; hold until the opposite touch."""
    up = prices.rolling(T).max().shift(1)
    down = prices.rolling(T).min().shift(1)
    touch = pd.DataFrame(np.nan, index=prices.index, columns=prices.columns)
    touch[prices <= down] = 1.0
    touch[prices >= up] = -1.0
    return _normalize_gross(touch.ffill().fillna(0.0))
