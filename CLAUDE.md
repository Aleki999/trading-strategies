# orb-trading-bot

Paper-trading bot for a 5-minute Opening Range Breakout (ORB) on CME Micro E-mini S&P 500
futures (MES), built on NautilusTrader. Market data comes from Databento (GLBX.MDP3) and paper
orders go to Interactive Brokers.

**Read `BUILD_SPEC.md` first. It is the task.** `research/paper_strategies/` holds the
research code it builds on. `orb_nautilus.py` there is a tested single-instrument ORB strategy
and the starting point.

## Hard rules
- **Never place real-money orders.** Live mode must stay disabled unless BOTH
  `TRADING_MODE=live` and `LIVE_TRADING_CONFIRMED=true` are set, and only the owner sets them.
  Do not test live mode.
- Never commit secrets. Credentials come from environment variables (see `.env.example`).
- Never hold a position overnight. Every code path must flatten by the configured time.
- No look-ahead: signals may only use data available at decision time. Tests must enforce this.

## Environment notes
- NautilusTrader 1.231 was used for the research code. With pandas 3, `BarDataWrangler`
  fails with "buffer source array is read-only". Build `Bar` objects directly
  (see `research/paper_strategies/run_nautilus_backtest.py::to_nautilus_bars`) or pin pandas < 3.
- Nautilus bar `ts_event` is the bar CLOSE time.
- Backtests that fill stop orders exactly at the trigger price are optimistic. On random-walk
  data this alone created a fake +0.25R/trade edge. Always model at least 1 tick of slippage
  on stop fills.
