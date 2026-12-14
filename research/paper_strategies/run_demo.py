"""Run every strategy on synthetic data to prove the pipeline works.

    python run_demo.py

The numbers printed are meaningless (random data). Replace the synthetic_data calls with
your own loaders to test for real.
"""
import warnings

import momentum_topk as mom
import orb_stocks_in_play as orb
import strategies_151 as s151
import synthetic_data as fake
from common import perf_stats, print_stats

warnings.filterwarnings("ignore", category=RuntimeWarning)


def main():
    print("== Foltice & Langer: overlapping top-K momentum (monthly) ==")
    px, mcap, bench = fake.monthly_stocks()
    for tpy in (1, 4, 12):
        p = mom.MomentumParams(top_k=7, trades_per_year=tpy, capital=50_000)
        rets, log = mom.backtest(px, mcap, p)
        print_stats(f"top7, {tpy}x/yr", perf_stats(rets, 12, bench))
    print(f"   last rebalance holdings: {log.iloc[-1]['holdings']}")

    print("\n== Zarattini, Barbon & Aziz: 5-min ORB on Stocks in Play (daily) ==")
    bars = fake.intraday_stocks()
    for name, p in [("ORB base (all stocks)", orb.ORBParams(min_rel_volume=0, top_n=None)),
                    ("ORB + RelVol, top 20", orb.ORBParams()),
                    ("15-min ORB + RelVol", orb.ORBParams(or_minutes=15))]:
        rets, trades = orb.backtest(bars, p)
        st = perf_stats(rets, 252)
        st["trades"] = len(trades)
        st["avg_R"] = round(trades["R"].mean(), 3) if len(trades) else float("nan")
        print_stats(name, st)

    print("\n== 151 Trading Strategies: futures and rule-based signals (daily) ==")
    fpx, fvol, foi = fake.daily_futures()
    tests = {
        "10.4 trend (12m, tanh)": s151.futures_trend(fpx),
        "10.4 trend (sign, 3m)": s151.futures_trend(fpx, lookback=63, smooth=False),
        "10.3 contrarian (weekly)": s151.futures_contrarian(fpx),
        "10.3.1 contrarian + vol/OI": s151.futures_contrarian(fpx, fvol, foi),
        "3.12 two MAs + 2% stop": s151.two_moving_averages(fpx, 10, 30),
        "3.13 three MAs": s151.three_moving_averages(fpx),
        "3.15 Donchian channel": s151.donchian_channel(fpx),
    }
    for name, w in tests.items():
        print_stats(name, perf_stats(s151.backtest_weights(w, fpx, cost_bps=1.0), 252))
    pair = s151.pairs_trading(fpx["ES"], fpx["NQ"])
    print_stats("3.8 pairs ES/NQ", perf_stats(s151.backtest_weights(pair, fpx[["ES", "NQ"]]), 252))
    mw = s151.price_momentum(px)
    print_stats("3.1 momentum 12-1 (stocks)", perf_stats(s151.backtest_weights(mw, px, 10), 12))


if __name__ == "__main__":
    main()
