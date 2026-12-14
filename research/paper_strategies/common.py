"""Shared helpers: performance statistics used by every strategy in this folder."""
from __future__ import annotations

import numpy as np
import pandas as pd


def perf_stats(returns: pd.Series, periods_per_year: int, benchmark: pd.Series | None = None) -> dict:
    """Summary statistics for a series of simple period returns.

    Mirrors the metrics the papers report: total return, annualized return (IRR/CAGR),
    volatility, Sharpe (rf = 0, as in Zarattini et al.), max drawdown, hit ratio,
    and alpha/beta from a simple regression on a benchmark.
    """
    r = returns.dropna()
    if r.empty:
        return {}
    equity = (1 + r).cumprod()
    years = len(r) / periods_per_year
    cagr = equity.iloc[-1] ** (1 / years) - 1 if years > 0 else np.nan
    vol = r.std(ddof=1) * np.sqrt(periods_per_year)
    sharpe = r.mean() / r.std(ddof=1) * np.sqrt(periods_per_year) if r.std(ddof=1) > 0 else np.nan
    mdd = (equity / equity.cummax() - 1).min()
    active = r[r != 0]
    out = {
        "total_return": equity.iloc[-1] - 1,
        "cagr": cagr,
        "volatility": vol,
        "sharpe": sharpe,
        "max_drawdown": mdd,
        "hit_ratio": (active > 0).mean() if len(active) else np.nan,
        "worst_period": r.min(),
        "periods": len(r),
    }
    if benchmark is not None:
        b = benchmark.reindex(r.index).dropna()
        x = r.reindex(b.index)
        if len(b) > 2 and b.var() > 0:
            beta = np.cov(x, b, ddof=1)[0, 1] / b.var(ddof=1)
            alpha = (x.mean() - beta * b.mean()) * periods_per_year
            out.update({"alpha_annual": alpha, "beta": beta})
    return out


def print_stats(name: str, stats: dict) -> None:
    pct = {"total_return", "cagr", "volatility", "max_drawdown", "hit_ratio", "worst_period", "alpha_annual"}
    parts = []
    for k, v in stats.items():
        if isinstance(v, float) and k in pct:
            parts.append(f"{k}={v:.2%}")
        elif isinstance(v, float):
            parts.append(f"{k}={v:.2f}")
        else:
            parts.append(f"{k}={v}")
    print(f"{name:<32} " + "  ".join(parts))
