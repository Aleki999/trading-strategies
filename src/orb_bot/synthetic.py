"""Random-walk MES 1-minute RTH bars. For testing the code only: results on this data mean nothing.

Bars are indexed by bar CLOSE time in UTC (Nautilus convention) and built from a finer
random walk (``substeps`` per minute) rounded to the 0.25 tick, so OHLC are consistent with a
real path. Sessions follow the exchange calendar (holidays skipped, early closes honoured) and
are localized in America/New_York, so DST changes are handled like real data.
"""
from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd

from orb_bot import calendar as cal

NY = "America/New_York"


def random_walk_bars(start: str = "2023-01-03", days: int = 300, seed: int = 7,
                     price: float = 4800.0, daily_vol: float = 0.01, substeps: int = 10,
                     tick: float = 0.25) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    frames = []
    d = pd.Timestamp(start).date()
    n = 0
    while n < days:
        if cal.is_trading_day(d):
            close_t = cal.session_close(d)
            minutes = (close_t.hour * 60 + close_t.minute) - (9 * 60 + 30)
            steps = minutes * substeps
            sigma = daily_vol / np.sqrt(steps)
            path = price * np.cumprod(1 + rng.normal(0, sigma, steps))
            path = np.round(path / tick) * tick
            prev = np.r_[np.round(price / tick) * tick, path[:-1]].reshape(minutes, substeps)
            path = path.reshape(minutes, substeps)
            o = prev[:, 0]
            high = np.maximum(path.max(1), o)
            low = np.minimum(path.min(1), o)
            ends = pd.Timestamp(d).tz_localize(None) + pd.Timedelta(hours=9, minutes=31) \
                + pd.to_timedelta(np.arange(minutes), unit="min")
            idx = pd.DatetimeIndex(ends).tz_localize(NY).tz_convert("UTC")
            frames.append(pd.DataFrame({"open": o, "high": high, "low": low, "close": path[:, -1],
                                        "volume": rng.lognormal(6, 0.5, minutes).round() + 1},
                                       index=idx))
            price = float(path[-1, -1])
            n += 1
        d += timedelta(days=1)
    return pd.concat(frames)
