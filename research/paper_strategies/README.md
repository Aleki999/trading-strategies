# Paper strategies: three SSRN papers coded for backtesting

| File | Paper | What it trades |
|---|---|---|
| `momentum_topk.py` | Foltice & Langer, *Profitable Momentum Trading Strategies for Individual Investors* (SSRN 2602320) | Long-only top 5-8 stocks by 6-month return, held 12 months, in overlapping tranches |
| `orb_stocks_in_play.py` | Zarattini, Barbon & Aziz (2024), *A Profitable Day Trading Strategy for the U.S. Equity Market* (SSRN 4729284) | 5-minute Opening Range Breakout on the top 20 "Stocks in Play" by relative volume |
| `orb_nautilus.py` | Same ORB rules | NautilusTrader strategy for one instrument (stock, or CME futures like MES/ES) that runs in backtest, paper and live |
| `strategies_151.py` | Kakushadze & Serur, *151 Trading Strategies* (SSRN 3247865) | Futures trend following and contrarian (sec. 10), momentum, pairs, moving averages, pivots, Donchian (sec. 3) |
| `common.py` | n/a | Performance stats: CAGR, Sharpe, max drawdown, hit ratio, alpha/beta |
| `synthetic_data.py` | n/a | Fake data with the right shape, used only for testing the code |
| `run_demo.py` | n/a | Runs every strategy on fake data |
| `run_nautilus_backtest.py` | n/a | Runs `orb_nautilus.py` in Nautilus's backtest engine |

```bash
pip install -r requirements.txt
python run_demo.py                 # all strategies, pandas backtests
python run_nautilus_backtest.py    # ORB inside NautilusTrader
```

**The numbers these scripts print are meaningless, because the data is random.** They only show that the code runs end to end. Before you draw any conclusion, replace the `synthetic_data` calls with real data.

## Paper rules and where they live in the code

### Momentum (Foltice & Langer)
- Rank stocks by 6-month total return and drop any with a market cap under $20M. Buy the top K (5-8 was best), equally weighted, and hold for 12 months.
- Overlapping version: split capital into `trades_per_year` tranches, each re-formed every 12 months, with starts staggered through the year. The paper's best frequencies are bi-yearly at $5k, tri-yearly at $10-15k, quarterly at $30-50k, bi-monthly at $100k and monthly at $250k and up.
- Costs follow the paper's equation (1): a $10 commission per order, a half bid/ask spread by cap tier, and the SEC fee. "Real turnover" is on by default, so a stock that stays in the portfolio pays one commission and no spread.
- Known weakness: the paper's portfolios lost heavily in 2007-08, and the authors suggest stop losses as future work.

### ORB on Stocks in Play (Zarattini et al.)
- Filters, using only information known at the time: open above $5, 14-day average volume of at least 1M shares, 14-day ATR above $0.50, relative volume of at least 1.0, then the top 20 by relative volume.
- Direction comes from the first 5-minute candle. Entry is a stop order at the range high or low, with a stop loss at 10% of ATR, and the position exits at 4:00 pm.
- Sizing risks 1% of equity per trade with leverage capped at 4x, and commissions are $0.0035 per share.
- Base strategy: `ORBParams(min_rel_volume=0, top_n=None)`. Other time frames: `ORBParams(or_minutes=15)`, or 30 or 60.

### 151 Trading Strategies
The book is a catalogue, so `strategies_151.py` codes the strategies you can actually trade, each tagged with its equation numbers. Every function returns target weights, and `backtest_weights()` lags them one bar so there is no look-ahead.

## Decisions I made where the papers are silent
- **ORB slippage** (`slippage_per_share`, default 0 to match the paper): the paper only charges commissions. I tested the code on pure random-walk data. Assuming fills exactly at the stop price created a fake edge of about +0.25R per trade. With exact real-price fills, that edge fell to zero (0.08R ± 0.08R), which confirms the code has no look-ahead. Adding $0.02 per share of slippage removed it. **Set it to $0.01-0.02 for realistic results**, and treat the paper's 1,600% return as an upper bound.
- **ORB leverage cap**: applied as 4x divided by 20 of equity per position, so 20 positions never exceed 4x in total.
- **ORB same-bar ambiguity**: if one bar touches both the entry and the stop, the code assumes the stop was hit. Use 1-minute bars, not 5-minute.
- **Momentum delistings**: a stock that delists while held is treated as sold at its last price.
- **Pairs trading**: the book defines "rich" and "cheap" but gives no entry rule, so I added a z-score entry at 2.0 and exit at 0.5.

## Real data you need
| Strategy | Data | Where |
|---|---|---|
| Momentum | Monthly total-return prices and market cap, **including delisted stocks** | CRSP through WRDS (ask Concordia's library whether you have access); Norgate or Sharadar are paid retail options |
| ORB | 1-minute bars for all US stocks, including delisted ones | Databento (US equities, `ohlcv-1m`), Massive (formerly Polygon) |
| Futures (151, sec. 10) | Daily continuous-contract prices, plus volume and open interest | Databento `GLBX.MDP3`, `ohlcv-1d` and `statistics`; handle contract rolls |

Survivorship bias matters most here. Testing momentum or ORB only on stocks that exist today will overstate returns.

## From backtest to paper trading
`orb_nautilus.py` is the same class you would run live. Swap the backtest engine for a `TradingNode` with the sandbox execution client (stage 1) or Interactive Brokers paper (stage 2). The Stocks-in-Play step, choosing the top 20 by relative volume at 9:35, has to run as a separate scanner that starts one strategy per selected stock. For futures, use MES first, since it's a tenth the size of ES.

This is research code, not financial advice.
