# Build spec: MES opening-range-breakout paper-trading bot

The owner is a finance student. The owner has chosen:
- **Strategy:** 5-minute ORB on MES, from Zarattini, Barbon & Aziz (2024), SSRN 4729284.
- **Data:** Databento live and historical, dataset `GLBX.MDP3`.
- **Execution:** Interactive Brokers **paper** account, through IB Gateway.
- **Framework:** NautilusTrader, with the same strategy class for backtest, sandbox, paper and live.

## 1. Strategy rules (keep them; the paper is the source of truth)
- Opening range = 09:30–09:35 New York time (CME equity futures RTH open).
- First 5-min candle bullish → buy-stop at the range high. Bearish → sell-stop at the range low. Doji → no trade.
- On fill, place a protective stop at 10% of the 14-day ATR from the fill price. ATR is computed on RTH sessions.
- Exit at the stop, otherwise flatten at 15:59 ET. At most one entry per day.
- Size = floor(min(1% equity / (stop_distance × $5), 4 × equity / (price × $5))) contracts.
  Skip the day if this is less than 1. MES multiplier is $5 and tick is 0.25.
- An optional relative-volume filter (`min_rel_volume`, default off) compares opening-range
  volume with its 14-day mean.

Start from `research/paper_strategies/orb_nautilus.py`. It already does all of the above for one
instrument and passed checks in Nautilus's BacktestEngine: entries at the range level, stop at
10% ATR, flat by 15:59, no leftover orders.

## 2. What to build
```
src/orb_bot/
  strategy.py      ORB strategy (from orb_nautilus.py), futures-aware
  risk.py          risk guard (below)
  config.py        typed settings from env / YAML; mode = backtest | sandbox | ib_paper | live
  node.py          builds the Nautilus TradingNode for sandbox / ib_paper / live
  backtest.py      BacktestNode/Engine runner on a Parquet catalog
  data.py          Databento historical download → Nautilus catalog, with cost check first
  alerts.py        optional Telegram/Discord webhook for fills, errors, halts
tests/             pytest
docker/            Dockerfile + docker-compose.yml (bot + IB Gateway)
.env.example
README.md          runbook
```

### Changes the strategy needs before it can run live
1. **Warm-up:** on start, request 20+ days of historical 1-min bars (`request_bars`) to seed
   ATR and opening-range volume, so the bot can trade on day 1 instead of after 14 days.
2. **Instruments and rolls:** MES rolls quarterly (H, M, U, Z). Trade the front contract and
   roll before expiry, following CME's standard roll date or a configurable N days before.
   Databento and IB must agree on the instrument ID: research Nautilus's guidance on mixing
   Databento data with IB execution (e.g. the IB adapter's Databento symbology option) and
   use the supported approach. Document the decision.
3. **Equity for sizing:** read from the IB account balance. Fall back to a configured value in
   backtest and sandbox modes.
4. **Timezone and DST:** all session times are in America/New_York. Add a test across a DST change.
5. **Holidays and early closes:** skip a day with no RTH open bar. Flatten 15 minutes before
   an early close if the calendar has one (CME early closes at 12:00 or 13:15 ET).

### Risk guard (risk.py), enforced outside the strategy logic
- Max daily loss (default 2% of starting-day equity): flatten, cancel, and halt until next session.
- Max contracts per order and per position (config).
- After an entry fill, if the protective stop is not ACCEPTED within N seconds, flatten immediately.
- On startup, reconcile with the broker. If an unexpected position exists, alert and flatten,
  or halt (configurable).
- Kill switch: if a `HALT` file exists or `ORB_HALT=1` is set, flatten and stop trading.
- Hard time stop: nothing open after the flatten time, checked on a timer, not only on bars.

### Modes
| mode | data | execution | notes |
|---|---|---|---|
| backtest | Databento historical, Parquet catalog | simulated | commissions plus 1-tick slippage on stop fills |
| sandbox | Databento live | Nautilus SandboxExecutionClient | no broker needed |
| ib_paper | Databento live | IB Gateway paper, port 4002 | default target |
| live | Databento live | IB Gateway live, port 4001 | blocked unless TRADING_MODE=live AND LIVE_TRADING_CONFIRMED=true |

### Costs in backtests
Look up and cite current IBKR MES fees: commission plus exchange and regulatory fees, per
side. Model 1 tick of slippage on stop entries and stop exits, none on the 15:59 market exit
(configurable).

### Data download (data.py)
- Download MES 1-min `ohlcv-1m` for a configurable range (default 2019-01-01 to the latest)
  using continuous or parent symbology, handling rolls.
- Call `metadata.get_cost` first, print the cost, and refuse to download above a budget arg
  (default $20). The owner has limited free credits.
- Write to a Nautilus Parquet catalog. Never commit data.

## 3. Tests (pytest, all must pass)
- Opening-range math, direction and doji handling.
- Sizing: risk cap vs leverage cap, and skip when the result is less than 1 contract.
- Stop placement and the reduce-only flag. Flatten at 15:59, with no position or order left after.
- Daily loss halt, kill switch, and the stop-not-accepted → flatten path.
- **No look-ahead:** on random-walk bars with exact fills, mean R per trade is statistically
  indistinguishable from 0 over at least 1,000 trades (see the sanity test described in CLAUDE.md).
- DST transition day.

## 4. Definition of done
1. `pytest` passes.
2. `python -m orb_bot.backtest --synthetic` runs and prints stats.
3. With `DATABENTO_API_KEY` set, `python -m orb_bot.data --start 2023-01-01 --budget 20`
   then `python -m orb_bot.backtest` runs on real MES data. Without a key this cannot run in
   the cloud, so make it ready and document the exact commands.
4. `docker compose up` brings up IB Gateway (paper) and the bot in `ib_paper` mode, using
   credentials from `.env`.
5. The README runbook covers setup, getting the Databento key, the IB paper account and market
   data subscription for CME, how to start, stop and halt, where the logs are, the daily
   checklist, and how live mode is locked.
6. Commit to `main` in small, clear commits and push.

Keep the backtest honest: report results with costs and slippage, and add no parameter tuning
beyond the paper's settings.
