"""Fake market data with the right shape, used only to check that the code runs end to end.

Results on this data mean nothing. Swap in real data (see README) before drawing conclusions.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def monthly_stocks(n_stocks: int = 300, years: int = 20, seed: int = 0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2000-01-31", periods=years * 12, freq="ME")
    drift = rng.normal(0.008, 0.006, n_stocks)
    vol = rng.uniform(0.05, 0.15, n_stocks)
    r = rng.normal(drift, vol, (len(idx), n_stocks))
    px = pd.DataFrame(100 * np.cumprod(1 + r, axis=0), index=idx,
                      columns=[f"S{i:03d}" for i in range(n_stocks)])
    # some listings start late and some stocks delist (NaN after delisting)
    for j in rng.choice(n_stocks, 40, replace=False):
        px.iloc[: rng.integers(12, 120), j] = np.nan
    for j in rng.choice(n_stocks, 40, replace=False):
        px.iloc[rng.integers(60, len(idx) - 1):, j] = np.nan
    shares_m = rng.lognormal(3.0, 1.2, n_stocks)  # millions of shares
    mcap = px * shares_m                            # $ millions
    bench = pd.Series(rng.normal(0.007, 0.045, len(idx)), index=idx, name="SPX")
    return px, mcap, bench


def daily_futures(n: int = 12, years: int = 10, seed: int = 1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2014-01-01", periods=years * 252)
    vols = rng.uniform(0.10, 0.35, n) / np.sqrt(252)
    trend = np.zeros((len(idx), n))
    for j in range(n):                               # slow regime-switching drift
        mu, k = 0.0, 0
        while k < len(idx):
            length = rng.integers(60, 250)
            mu = rng.normal(0, 0.0006)
            trend[k:k + length, j] = mu
            k += length
    r = trend + rng.normal(0, vols, (len(idx), n))
    names = ["ES", "NQ", "YM", "RTY", "ZN", "ZB", "CL", "NG", "GC", "SI", "6E", "6J"][:n]
    px = pd.DataFrame(100 * np.cumprod(1 + r, axis=0), index=idx, columns=names)
    volume = pd.DataFrame(rng.lognormal(12, 0.3, px.shape), index=idx, columns=names)
    oi = pd.DataFrame(rng.lognormal(13, 0.1, px.shape), index=idx, columns=names).rolling(5, 1).mean()
    return px, volume, oi


def intraday_stocks(n_stocks: int = 40, n_days: int = 80, seed: int = 2) -> pd.DataFrame:
    """1-minute regular-hours bars, 9:30-16:00 New York time."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2024-01-02", periods=n_days)
    minutes = pd.timedelta_range("9:30:00", "15:59:00", freq="1min")
    rows = []
    for i in range(n_stocks):
        price = rng.uniform(20, 150)
        for d in days:
            in_play = rng.random() < 0.08            # occasional news day: volume + trend
            day_vol = rng.uniform(0.015, 0.03) * (2.0 if in_play else 1.0)
            drift = rng.normal(0, day_vol / 390) * (3 if in_play else 1)
            r = rng.normal(drift, day_vol / np.sqrt(390), len(minutes))
            close = price * np.cumprod(1 + r)
            open_ = np.r_[price * (1 + rng.normal(0, 0.005)), close[:-1]]
            noise = np.abs(rng.normal(0, day_vol / np.sqrt(390), len(minutes))) * close
            high = np.maximum(open_, close) + noise
            low = np.minimum(open_, close) - noise
            base_v = rng.lognormal(8.6, 0.4, len(minutes))
            base_v[:30] *= 4                          # U-shaped intraday volume
            vol = base_v * (rng.uniform(3, 12) if in_play else 1.0)
            ts = pd.DatetimeIndex(d + minutes).tz_localize("America/New_York")
            rows.append(pd.DataFrame({"ticker": f"T{i:02d}", "ts": ts, "open": open_, "high": high,
                                      "low": low, "close": close, "volume": vol.round()}))
            price = close[-1]
    return pd.concat(rows, ignore_index=True)
