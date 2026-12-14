# orb-trading-bot

5-minute Opening Range Breakout (ORB) bot for CME Micro E-mini S&P 500 futures (MES), built on
NautilusTrader with Databento market data and Interactive Brokers **paper** execution.
Strategy: Zarattini, Barbon & Aziz (2024), *A Profitable Day Trading Strategy for the U.S.
Equity Market*, SSRN 4729284. Research code lives in `research/paper_strategies/`; the build
spec is `BUILD_SPEC.md`.

**Paper trading only. Live mode is locked (see [Live mode lock](#live-mode-lock)).
This is research software, not financial advice.**

---

## 1. What it does

| Rule | Implementation |
|---|---|
| Opening range 09:30-09:35 ET | first five 1-min bars; decision when the 09:35 bar closes |
| Direction | bullish candle -> buy-stop at the range high; bearish -> sell-stop at the low; doji -> no trade |
| Protective stop | 10% of the 14-day RTH ATR from the fill price, reduce-only, GTC |
| Exit | stop, else flatten at 15:59 ET (15 min before a 13:15 early close); max one entry per day |
| Size | `floor(min(1% equity / (stop x $5), 4 x equity / (price x $5)))`; skip if < 1 |
| Relative volume filter | `ORB_MIN_REL_VOLUME`, default 0 (off) |

Code map:

```
src/orb_bot/
  strategy.py    ORB strategy (Nautilus Strategy) + pure helpers (sizing, direction, TR)
  risk.py        risk guard: daily loss halt, size caps, stop-ack watchdog, kill switch, time stop
  calendar.py    holidays, early closes, MES expiry / roll dates (America/New_York)
  config.py      typed settings from env / YAML, mode locks
  node.py        TradingNode for sandbox / ib_paper / live
  backtest.py    BacktestEngine runner with IBKR costs and 1-tick stop slippage
  data.py        Databento download -> Parquet catalog, cost check first
  alerts.py      Discord / Telegram webhook alerts
  instruments.py MES contract definition, bar helpers
  synthetic.py   random-walk bars for tests
tests/           pytest (44 tests)
docker/          Dockerfile;  docker-compose.yml at the repo root
```

## 2. Setup

Python 3.12+ (tested with 3.13 and NautilusTrader 1.231.0).

```bash
git clone <this repo> && cd trading-strategies
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # then fill it in; never commit .env
```

Check everything works (no keys needed):

```bash
pytest                                   # ~75 s; the no-look-ahead test runs 1,500 sessions
python -m orb_bot.backtest --synthetic   # random-walk data: the P&L is meaningless
```

### Databento key
1. Sign up at databento.com (new accounts get free credits).
2. Portal -> API Keys -> copy the key (starts with `db-`) into `.env` as `DATABENTO_API_KEY`.
3. The bot uses dataset `GLBX.MDP3` (CME Globex). Live streaming of CME data on Databento needs
   a live-data plan or license for GLBX.MDP3; check the portal before running sandbox / paper.

### Interactive Brokers paper account
1. Open an IBKR account (Pro). In Client Portal: Settings -> Paper Trading Account -> create it.
   Note the paper username and the paper account id (starts with `DU`).
2. Futures permission: Settings -> Trading Permissions -> Futures (United States). It must be
   enabled on the live account; the paper account inherits it.
3. Market data: subscribe the live account to CME real-time futures data (e.g. "CME Real-Time
   (NP, L1)", or a bundle that includes it), then in Settings -> Paper Trading Account turn on
   **Share real-time market data subscriptions with paper account**. The bot's signals come
   from Databento, but IB uses its own data to simulate paper fills and may reject or delay
   futures orders without it.
4. Put the paper **username** / password in `.env` (`TWS_USERNAME`, `TWS_PASSWORD`) and the
   paper account id in `IB_ACCOUNT_ID`. The bot refuses any account id not starting with `D`.

## 3. Backtest on real MES data

```bash
export DATABENTO_API_KEY=db-...          # or put it in .env and `set -a; source .env; set +a`
python -m orb_bot.data --start 2023-01-01 --cost-only       # prints the price, downloads nothing
python -m orb_bot.data --start 2023-01-01 --budget 20       # refuses if cost > $20, asks y/N
python -m orb_bot.backtest                                  # all data in ./catalog
python -m orb_bot.backtest --start 2024-01-01 --end 2024-12-31
```

* `data.py` downloads `ohlcv-1m` for the continuous contract `MES.v.0` (front month by volume;
  Databento handles the daily roll mapping) and stores it as instrument `MES.XCME` in a
  Nautilus Parquet catalog under `catalog/` (raw DBN files in `data/`). Both are git-ignored.
* The default start is 2019-01-01; run `--cost-only` first, the full history may exceed $20.
* Databento stamps bars at the interval open; they are shifted to the close, which is the
  Nautilus convention (`ts_event` = bar close).
* Known limitation: on the continuous series the true range of a roll day includes the
  calendar-spread gap, which slightly inflates the ATR (and so the stop) for 14 days per quarter.

### Costs used in backtests
Per contract per side, all-in **$0.62** (`ORB_COMMISSION_PER_SIDE`):

| Component | USD | Source |
|---|---|---|
| IBKR commission, micro index futures | 0.25 | IBKR micro futures page (fixed rate, plus fees) |
| CME exchange fee, MES (non-member) | 0.35 | IBKR "Fees charged to offset CME exchange and regulatory fees" page lists MES at $0.353 |
| NFA regulatory fee | 0.02 | IBKR CME fee page (regulatory fee recovery ~ $0.02) |

Sources: [IBKR futures commissions](https://www.interactivebrokers.com/en/pricing/commissions-futures.php),
[IBKR CME exchange and regulatory fees](https://www.interactivebrokers.com/en/accounts/fees/CME.php),
[IBKR micro futures](https://www.interactivebrokers.com/en/trading/micro-futures-comparison.php).
Retrieved Dec 2026 from search results (the pages themselves could not be opened from the build
environment): **verify against your own account's schedule** and set the override if it differs.

Slippage: 1 tick ($1.25) on every stop fill (entry and protective stop), 0 on the 15:59 market
exit (`ORB_SLIPPAGE_TICKS_STOP`, `ORB_SLIPPAGE_TICKS_MARKET`). Fills exactly at the trigger
are optimistic (see `CLAUDE.md`). Results are reported after costs; no parameters are tuned.

## 4. Run the bot

### Modes

| mode | data | execution | command |
|---|---|---|---|
| backtest | Parquet catalog | simulated | `python -m orb_bot.backtest` |
| sandbox | Databento live | Nautilus sandbox (no broker) | `python -m orb_bot.node --mode sandbox` |
| ib_paper | Databento live | IB Gateway paper, port 4002 | `python -m orb_bot.node` (default) |
| live | Databento live | IB Gateway live, port 4001 | locked |

`python -m orb_bot.node --dry-run` validates the settings and prints the contract it will
trade, without connecting to anything.

### Run with Docker (IB Gateway + bot)

```bash
cp .env.example .env   # fill DATABENTO_API_KEY, TWS_USERNAME, TWS_PASSWORD, IB_ACCOUNT_ID
docker compose up -d --build
docker compose logs -f orb-bot
```

* `ib-gateway` is [gnzsnz/ib-gateway](https://github.com/gnzsnz/ib-gateway-docker), hard-coded to
  `TRADING_MODE=paper`. Approve the IBKR 2FA prompt on your phone at first login. VNC on
  `localhost:5900` if you set `VNC_SERVER_PASSWORD`.
* The bot connects to `ib-gateway:4004` (the image's paper API port inside the Docker network).
  The paper API is also published on `localhost:4002` for running the bot outside Docker.
* The bot exits at 17:05 ET each day once flat and Docker restarts it; on restart it selects
  the current front contract, so quarterly rolls happen automatically.

### Run without Docker
Start IB Gateway (or TWS) yourself, log into the **paper** account, enable the API
(Configure -> Settings -> API: "Enable ActiveX and Socket Clients", port 4002 for Gateway /
7497 for TWS, untick "Read-Only API"). Then:

```bash
set -a; source .env; set +a
python -m orb_bot.node --mode sandbox     # stage 1: no broker, simulated fills
python -m orb_bot.node                    # stage 2: IB paper
```

### Stop, halt, resume

| Action | How |
|---|---|
| Stop (flattens first) | `docker compose stop orb-bot` or Ctrl-C |
| Kill switch (flatten + no new trades) | `touch control/HALT` (Docker) or `touch HALT` (local), or `ORB_HALT=1` |
| Resume after kill switch | `rm control/HALT`; trading resumes at the next session |
| Max daily loss hit | automatic flatten + halt until the next session |
| Unexpected position at startup | flattened (default) or halt (`ORB_UNEXPECTED_POSITION_ACTION=halt`, needs a restart) |

### Logs
* Docker: `docker compose logs orb-bot`; files in `./logs/` (Nautilus log `orb_ib_paper*.log`,
  DEBUG level in the file, INFO on the console).
* Local: `./logs/`. Alerts (fills, rejects, risk breaches, rolls) also go to
  `ALERT_WEBHOOK_URL` if set.

## 5. Risk guard

Enforced by `risk.py`, separate from the signal logic, checked on every bar, on a 5-second
timer in live modes, and on scheduled time alerts:

* **Max daily loss** 2% of the session's starting equity (realized + unrealized): flatten,
  cancel, halt until the next session.
* **Max contracts** per order and per position (`ORB_MAX_ORDER_QTY`, `ORB_MAX_POSITION_QTY`, default 10).
* **Stop watchdog:** if the protective stop is not ACCEPTED within 5 s of the entry fill (or is
  rejected / denied), flatten immediately.
* **Startup reconciliation** with the broker (Nautilus reconciliation on, 24 h lookback); an
  open position at startup is unexpected because the bot never holds overnight.
* **Kill switch:** `HALT` file or `ORB_HALT=1`.
* **Hard time stop:** a time alert at the flatten time closes anything still open even if no bar
  arrives; any exposure seen after the flatten time is closed.
* Equity for sizing comes from the IB account balance; backtest / sandbox use
  `ORB_EQUITY_FALLBACK` (default $25,000). In IB modes, no balance -> no trade.

## 6. Design decisions

**Instrument IDs (Databento data + IB orders).** Both adapters use ISO MIC venues. Databento's
`use_exchange_as_venue=True` names CME Globex futures `MESH7.XCME`; the IB adapter with
`symbology_method=IB_SIMPLIFIED`, `convert_exchange_to_mic_venue=True` (plus
`symbol_to_mic_venue={"MES": "XCME"}`) maps IB's `MESH7` on `CME` to the same `MESH7.XCME`.
Orders route to the IB execution client through `RoutingConfig(default=True)`, and the account
balance is read from the `INTERACTIVE_BROKERS` venue. This is the Nautilus-supported way to mix
Databento data with IB execution; it was checked with the adapter's own conversion functions.

**Rolls.** MES expires on the third Friday of H/M/U/Z. The bot trades the front contract and
switches on CME's standard roll date (the Thursday 8 days before expiry), or
`ORB_ROLL_DAYS_BEFORE` days before. The contract is chosen at startup; a running bot that
crosses the roll date stops opening trades, alerts, and is restarted by the daily exit.
`ORB_CONTRACT=MESH7` forces a contract.

**Warm-up.** On start the strategy requests 30 calendar days of 1-min bars from Databento
(`request_bars`) to seed the ATR and opening-range volume, so it can trade on day 1. If it
starts after 09:35 it does not enter that day.

**Calendar.** All times are America/New_York, so DST is handled by the timezone database
(tested across the March 2024 change). US equity holidays are skipped; NYSE half days
(July 3, day after Thanksgiving, Dec 24) close CME equity futures at 13:15 ET, so the bot
flattens at 13:00. Other early closes (e.g. 12:00 ET) go in the YAML `extra_early_closes`.
A day with no 09:30 bar is skipped.

## 7. Daily checklist

Before 09:25 ET:
1. `docker compose ps`: both containers up; gateway logged in (2FA approved if prompted).
2. `docker compose logs --since 12h orb-bot`: "started", the expected contract, warm-up shows
   `ATR days=14`, no ERROR lines.
3. No `control/HALT` file unless you meant it.
4. IB paper account: no open positions or orders left from yesterday.

After 16:00 ET:
5. Check the alert channel / logs for the entry, the exit reason and realized P&L.
6. Confirm the position is flat in IB (the bot flattens at 15:59; check anyway).
7. Around the roll Thursday (8 days before the 3rd Friday of Mar/Jun/Sep/Dec) check the new
   contract appears in the logs after the 17:05 restart.

## 8. Live mode lock

Live trading needs **all** of:
1. `TRADING_MODE=live` **and** `LIVE_TRADING_CONFIRMED=true` in the environment (config refuses
   otherwise, even with `--mode live`);
2. a non-paper gateway on port 4001: `docker-compose.yml` hard-codes the gateway to paper and the
   bot to `ib_paper`, so the owner must edit that file deliberately.

`ib_paper` refuses ports 4001 / 7496 and account ids that do not start with `D`. Only the owner
should ever change these. Live mode has not been tested.

## 9. Status

* Built and tested in a cloud container: `pytest` (44 tests) passes; synthetic backtest runs;
  the sandbox and IB-paper nodes build (IB-paper retries `127.0.0.1:4002` when no gateway is up);
  the bot image builds and starts.
* Not yet run against real Databento data or a real IB paper account (no credentials in the
  build environment). The first real check is `python -m orb_bot.node --mode sandbox` with a
  Databento key, then `docker compose up` with the IB paper login.
