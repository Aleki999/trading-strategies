"""Hand-built 1-minute MES bars for deterministic engine tests."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from orb_bot import calendar as cal

NY = "America/New_York"


def day_bars(d: date, base: float, day_range: float = 10.0, or_shape: str = "bull",
             after: list[float] | None = None, close_time: str | None = None,
             start_time: str = "09:30") -> pd.DataFrame:
    """One RTH session of 1-min bars, indexed by bar CLOSE (UTC).

    Opening range (09:30-09:35): open=base, the 5 bars span [base-2, base+2] and close at
    base+1 (bull), base-1 (bear) or base (doji). After the OR, price follows ``after`` (one
    close per bar, defaults to flat at the OR close) with +-0.5 wicks, and a single bar at
    11:00 widens the day to ``day_range`` so the true range is controlled.
    """
    close_t = pd.Timestamp(close_time or cal.session_close(d).strftime("%H:%M")).time()
    t0 = pd.Timestamp(f"{d} {start_time}")
    n = int((pd.Timestamp(f"{d} {close_t}") - t0).total_seconds() // 60)
    starts = t0 + pd.to_timedelta(np.arange(n), unit="min")
    or_close = {"bull": base + 1, "bear": base - 1, "doji": base}[or_shape]
    o = np.full(n, or_close)
    c = np.full(n, or_close)
    k = int((pd.Timestamp(f"{d} 09:35") - t0).total_seconds() // 60)
    k = max(k, 0)
    if k:
        o[:k] = base
        c[:k] = np.linspace(base, or_close, k + 1)[1:] if or_shape != "doji" else base
        o[1:k] = c[:k - 1]
    if after is not None:
        m = min(len(after), n - k)
        c[k:k + m] = after[:m]
        c[k + m:] = after[m - 1] if m else or_close
        o[k:] = np.r_[c[k - 1] if k else base, c[k:-1]]
    h = np.maximum(o, c) + 0.5
    l = np.minimum(o, c) - 0.5
    if k:
        h[:k] = np.maximum(h[:k], base)
        l[:k] = np.minimum(l[:k], base)
        h[1], l[2] = base + 2, base - 2
    j = int((pd.Timestamp(f"{d} 11:00") - t0).total_seconds() // 60)
    if 0 <= j < n and after is None:
        l[j] = min(l[j], base + 2 - day_range)
    idx = pd.DatetimeIndex(starts + pd.Timedelta(minutes=1)).tz_localize(NY).tz_convert("UTC")
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 100.0}, index=idx)


def warmup(start: date, n: int = 15, base: float = 5000.0, day_range: float = 10.0,
           shape: str = "doji") -> tuple[pd.DataFrame, date]:
    """``n`` trading days of doji sessions (no trades) with a true range of ``day_range``."""
    frames, d = [], start
    while len(frames) < n:
        if cal.is_trading_day(d):
            frames.append(day_bars(d, base, day_range, shape))
        d += timedelta(days=1)
    while not cal.is_trading_day(d):
        d += timedelta(days=1)
    return pd.concat(frames), d
