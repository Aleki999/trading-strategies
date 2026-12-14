"""5-minute Opening Range Breakout on CME MES (Zarattini, Barbon & Aziz 2024, SSRN 4729284).

Built from ``research/paper_strategies/orb_nautilus.py``. The same class runs in a backtest,
the sandbox, IB paper and (locked) live.

Rules (the paper is the source of truth; no tuning)
  * Opening range = 09:30-09:35 New York time.
  * Bullish first 5-min candle -> buy-stop at the range high; bearish -> sell-stop at the
    range low; doji -> no trade. Optional relative-volume filter (off by default).
  * On fill: protective stop at 10% of the 14-day RTH ATR from the fill price (reduce-only).
  * Exit at the stop, otherwise flatten at 15:59 ET (15 min before an early close).
    At most one entry per day.
  * Size = floor(min(1% equity / (stop_dist x $5), 4 x equity / (price x $5))).

Look-ahead: every decision uses only bars whose CLOSE time (Nautilus ``ts_event``) is at or
before the decision time. ATR and opening-range volume averages use completed days only.
"""
from __future__ import annotations

import math
import os
import signal
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import pandas as pd

from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.events import (OrderAccepted, OrderDenied, OrderFilled, OrderRejected,
                                          PositionClosed)
from nautilus_trader.model.identifiers import InstrumentId, Venue
from nautilus_trader.model.objects import Currency
from nautilus_trader.trading.strategy import Strategy

from orb_bot import calendar as cal
from orb_bot.alerts import Alerter
from orb_bot.risk import Breach, RiskGuard

NY = "America/New_York"


# ====================================================================== pure helpers
def parse_hhmm(s: str) -> time:
    h, m = s.split(":")[:2]
    return time(int(h), int(m))


def size_contracts(equity: float, stop_dist: float, price: float, multiplier: float,
                   risk_per_trade: float = 0.01, max_leverage: float = 4.0) -> int:
    """floor(min(risk cap, leverage cap)); 0 means skip the day."""
    if equity <= 0 or stop_dist <= 0 or price <= 0:
        return 0
    risk_cap = risk_per_trade * equity / (stop_dist * multiplier)
    lev_cap = max_leverage * equity / (price * multiplier)
    return max(0, math.floor(min(risk_cap, lev_cap)))


def direction(or_open: float, or_close: float) -> int:
    """+1 bullish, -1 bearish, 0 doji."""
    if or_close > or_open:
        return 1
    if or_close < or_open:
        return -1
    return 0


def true_range(high: float, low: float, prev_close: float | None) -> float:
    if prev_close is None:
        return high - low
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


@dataclass
class TradeRecord:
    day: date
    direction: int
    qty: float
    entry_px: float
    stop_dist: float
    exit_px: float | None = None
    pnl: float | None = None             # USD, after commissions, from Nautilus
    exit_reason: str = ""

    @property
    def r_multiple(self) -> float | None:
        if self.exit_px is None or not self.stop_dist:
            return None
        return (self.exit_px - self.entry_px) * self.direction / self.stop_dist


# ====================================================================== config
class ORBConfig(StrategyConfig, frozen=True):
    instrument_id: InstrumentId
    bar_type: BarType                    # 1-minute bars, ts_event = bar close
    bar_minutes: int = 1
    or_minutes: int = 5
    session_open: str = "09:30"
    session_close: str = "16:00"
    flatten_time: str = "15:59"
    minutes_before_early_close: int = 15
    extra_early_closes: dict[str, str] | None = None   # {"2026-12-24": "12:00"}
    lookback_days: int = 14
    stop_atr_frac: float = 0.10
    risk_per_trade: float = 0.01
    max_leverage: float = 4.0
    min_rel_volume: float = 0.0
    require_open_bar: bool = True        # skip a day with no 09:30 bar (holiday / bad data)
    use_calendar: bool = True            # skip exchange holidays
    account_currency: str = "USD"
    account_venue: str | None = None     # IB: "INTERACTIVE_BROKERS"; default instrument venue
    equity_fallback: float | None = None  # backtest / sandbox only
    warmup_days: int = 0                 # live: request this many calendar days of bars
    check_roll: bool = False             # live: stop new entries once past the roll date
    roll_days_before: int | None = None
    daily_exit_time: str | None = None   # live: exit the process when flat at this time
    # risk guard
    max_daily_loss_pct: float = 0.02
    max_order_qty: int = 10
    max_position_qty: int = 10
    stop_ack_timeout_secs: float = 5.0
    unexpected_position_action: str = "flatten"
    halt_file: str = "HALT"
    guard_interval_secs: float = 0.0     # >0: periodic guard timer (live)
    alert_webhook_url: str = ""
    telegram_chat_id: str = ""


# ====================================================================== strategy
class ORBStrategy(Strategy):
    def __init__(self, config: ORBConfig) -> None:
        super().__init__(config)
        c = config
        self.instrument = None
        self.open_t = parse_hhmm(c.session_open)
        self.regular_close = parse_hhmm(c.session_close)
        self.regular_flatten = parse_hhmm(c.flatten_time)
        self.or_end = (datetime.combine(date(2000, 1, 1), self.open_t)
                       + timedelta(minutes=c.or_minutes)).time()
        self.extra_early = {date.fromisoformat(k): parse_hhmm(v)
                            for k, v in (c.extra_early_closes or {}).items()}
        self.true_ranges: deque[float] = deque(maxlen=c.lookback_days)
        self.or_volumes: deque[float] = deque(maxlen=c.lookback_days)
        self.prev_close: float | None = None
        self.guard = RiskGuard(c.max_daily_loss_pct, c.max_order_qty, c.max_position_qty,
                               c.stop_ack_timeout_secs, c.unexpected_position_action, c.halt_file)
        self.alerts = Alerter(c.alert_webhook_url, c.telegram_chat_id)
        self.trades: list[TradeRecord] = []
        self.breaches: list[Breach] = []
        self.roll_due = False
        self._warming = False
        self._hist: list[Bar] = []
        self._pending: list[Bar] = []
        self._last_ts = 0
        self._stop_ids: set = set()
        self._open_trade: TradeRecord | None = None
        self._reset_day(None)

    # ------------------------------------------------------------------ lifecycle
    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"Instrument {self.config.instrument_id} not found")
            self.alerts.send(f"ERROR instrument {self.config.instrument_id} not found; stopping")
            self.stop()
            return
        self._reconcile_on_start()
        if self.config.warmup_days > 0:
            self._warming = True
            start = self.clock.utc_now() - timedelta(days=self.config.warmup_days)
            self.request_bars(self.config.bar_type, start=start, callback=self._on_warmup_done)
        self.subscribe_bars(self.config.bar_type)
        if self.config.guard_interval_secs > 0:
            self.clock.set_timer("risk_guard", timedelta(seconds=self.config.guard_interval_secs),
                                 callback=lambda _e: self._guard_check())
        self.alerts.send(f"started {self.config.instrument_id} (strategy {self.id})")

    def on_stop(self) -> None:
        if self.instrument is not None:
            self.flatten("strategy stopping")

    # ------------------------------------------------------------------ warm-up
    def on_historical_data(self, data) -> None:
        if isinstance(data, Bar):
            self._hist.append(data)

    def _on_warmup_done(self, _request_id) -> None:
        bars = sorted(self._hist, key=lambda b: b.ts_event)
        for bar in bars:
            self._process_bar(bar, live=False)
        self.log.info(f"Warm-up: {len(bars)} bars, ATR days={len(self.true_ranges)}")
        self._hist.clear()
        self._warming = False
        pending, self._pending = self._pending, []
        for bar in pending:
            self._process_bar(bar, live=True)

    # ------------------------------------------------------------------ daily state
    def _reset_day(self, day: date | None) -> None:
        self.day = day
        self.d_high = self.d_low = self.d_close = None
        self.or_open = self.or_high = self.or_low = self.or_close = None
        self.or_volume = 0.0
        self.or_done = False
        self.skip_day = False
        self.flattened = False
        self.entered = False
        self.entry_order_id = None
        self.stop_dist = None
        self.dir = 0
        self.session_started = False
        if day is not None:
            self.close_t = cal.session_close(day, self.regular_close, self.extra_early)
            self.flatten_t = cal.flatten_time(day, self.regular_flatten, self.regular_close,
                                              self.config.minutes_before_early_close,
                                              self.extra_early)
        else:
            self.close_t, self.flatten_t = self.regular_close, self.regular_flatten

    def _roll_day(self, new_day: date) -> None:
        """Close yesterday's RTH stats (true range, OR volume), then reset."""
        if self.d_high is not None:
            self.true_ranges.append(true_range(self.d_high, self.d_low, self.prev_close))
            self.or_volumes.append(self.or_volume)
            self.prev_close = self.d_close
        self._reset_day(new_day)

    def _start_session(self, live: bool) -> None:
        """First RTH bar of the day: guard session, time alerts, roll check."""
        self.session_started = True
        if not live:
            return
        self.guard.new_session(self.day, self._equity_now())
        self._set_alert(f"flatten-{self.day}", self.flatten_t, self._on_flatten_alert)
        if self.config.daily_exit_time:
            self._set_alert(f"exit-{self.day}", parse_hhmm(self.config.daily_exit_time),
                            self._on_daily_exit)
        if self.config.check_roll:
            want = cal.front_symbol(self.day, self.config.instrument_id.symbol.value[:-2],
                                    self.config.roll_days_before)
            if self.config.instrument_id.symbol.value != want:
                self.roll_due = True
                self.alerts.send(f"ROLL due: trading {self.config.instrument_id.symbol} but "
                                 f"front contract is {want}. No new entries; restart the bot.")

    def _set_alert(self, name: str, t: time, callback) -> None:
        ts = pd.Timestamp(datetime.combine(self.day, t), tz=NY).tz_convert("UTC")
        if ts.value > self.clock.timestamp_ns() and name not in self.clock.timer_names:
            self.clock.set_time_alert(name, ts.to_pydatetime(), callback)

    # ------------------------------------------------------------------ bars
    def on_bar(self, bar: Bar) -> None:
        if self._warming:
            self._pending.append(bar)
            return
        self._process_bar(bar, live=True)

    def _process_bar(self, bar: Bar, live: bool) -> None:
        if bar.ts_event <= self._last_ts:
            return                                          # duplicate (history/live overlap)
        self._last_ts = bar.ts_event
        end = pd.Timestamp(bar.ts_event, unit="ns", tz="UTC").tz_convert(NY)
        start = end - pd.Timedelta(minutes=self.config.bar_minutes)
        if start.date() != self.day:
            self._roll_day(start.date())
        if self.config.use_calendar and not cal.is_trading_day(self.day):
            return
        st = start.time()
        if not (self.open_t <= st < self.close_t):
            if live:
                self._guard_check()
            return

        if not self.session_started:
            self._start_session(live)
            if self.config.require_open_bar and st != self.open_t:
                self.skip_day = True
                self.log.warning(f"{self.day}: no {self.open_t} RTH open bar; no trade today")

        h, l, c = float(bar.high), float(bar.low), float(bar.close)
        self.d_high = h if self.d_high is None else max(self.d_high, h)
        self.d_low = l if self.d_low is None else min(self.d_low, l)
        self.d_close = c

        if st < self.or_end:                                # inside the opening range
            if self.or_open is None:
                self.or_open = float(bar.open)
            self.or_high = h if self.or_high is None else max(self.or_high, h)
            self.or_low = l if self.or_low is None else min(self.or_low, l)
            self.or_close = c
            self.or_volume += float(bar.volume)
            if end.time() >= self.or_end and not self.or_done:
                self.or_done = True
                if live:
                    self._on_opening_range()
            return

        if not self.or_done:                                # OR's last bar missing
            self.or_done = True
            if live and self.or_open is not None:
                self._on_opening_range()

        if live:
            if end.time() >= self.flatten_t and not self.flattened:
                self.flattened = True
                self.flatten("flatten time")
            self._guard_check()

    # ------------------------------------------------------------------ equity
    def _equity(self) -> float | None:
        venue = Venue(self.config.account_venue) if self.config.account_venue \
            else self.config.instrument_id.venue
        account = self.portfolio.account(venue)
        bal = None
        if account is not None:
            money = account.balance_total(Currency.from_str(self.config.account_currency))
            bal = float(money.as_double()) if money is not None else None
        if bal and bal > 0:
            return bal
        return self.config.equity_fallback

    def _equity_now(self) -> float | None:
        eq = self._equity()
        if eq is None:
            return None
        upnl = self.portfolio.unrealized_pnl(self.config.instrument_id)
        return eq + (float(upnl.as_double()) if upnl is not None else 0.0)

    # ------------------------------------------------------------------ entry
    def _on_opening_range(self) -> None:
        cfg = self.config
        if self.guard.halted or self.guard.kill_switch_active():
            self.log.warning(f"Halted ({self.guard.halted_reason}); no entry")
            return
        if self.roll_due or self.skip_day or self.entered:
            return
        if len(self.true_ranges) < cfg.lookback_days:
            self.log.info(f"Warming up ATR ({len(self.true_ranges)}/{cfg.lookback_days} days)")
            return
        self.dir = direction(self.or_open, self.or_close)
        if self.dir == 0:
            self.log.info("Doji opening range: no trade")
            return
        if cfg.min_rel_volume > 0:
            avg = sum(self.or_volumes) / len(self.or_volumes)
            rel = self.or_volume / avg if avg > 0 else 0.0
            if rel < cfg.min_rel_volume:
                self.log.info(f"Relative volume {rel:.2f} < {cfg.min_rel_volume}: no trade")
                return
        atr = sum(self.true_ranges) / len(self.true_ranges)
        tick = float(self.instrument.price_increment)
        self.stop_dist = max(tick, round(cfg.stop_atr_frac * atr / tick) * tick)
        level = self.or_high if self.dir > 0 else self.or_low
        equity = self._equity()
        if equity is None:
            self.log.error("No account equity available; no trade")
            self.alerts.send("ERROR no account equity; skipped entry")
            return
        mult = float(self.instrument.multiplier)
        qty = size_contracts(equity, self.stop_dist, level, mult, cfg.risk_per_trade, cfg.max_leverage)
        if qty < 1:
            self.log.warning("Size < 1 contract: account too small for this stop distance; skip")
            return
        capped = self.guard.allowed_qty(qty, self._net_position())
        if capped < qty:
            self.log.warning(f"Risk guard caps size {qty} -> {capped}")
        if capped < 1:
            return
        order = self.order_factory.stop_market(
            instrument_id=cfg.instrument_id,
            order_side=OrderSide.BUY if self.dir > 0 else OrderSide.SELL,
            quantity=self.instrument.make_qty(capped),
            trigger_price=self.instrument.make_price(level),
            time_in_force=TimeInForce.DAY,
        )
        self.entry_order_id = order.client_order_id
        self.entered = True                                 # at most one entry per day
        self.submit_order(order)
        self.log.info(f"{'BUY' if self.dir > 0 else 'SELL'} stop {capped} @ {level:.2f}, "
                      f"ATR={atr:.2f}, stop distance={self.stop_dist:.2f}, equity={equity:,.0f}")

    # ------------------------------------------------------------------ order events
    def on_order_filled(self, event: OrderFilled) -> None:
        if event.client_order_id == self.entry_order_id:
            fill = float(event.last_px)
            self.guard.entry_filled(event.ts_event)
            self._submit_protective_stop(fill, event.last_qty)
            if self._open_trade is None:
                self._open_trade = TradeRecord(self.day, self.dir, 0.0, fill, self.stop_dist)
            t = self._open_trade
            t.entry_px = (t.entry_px * t.qty + fill * float(event.last_qty)) / (t.qty + float(event.last_qty))
            t.qty += float(event.last_qty)
            self.alerts.send(f"FILL entry {event.order_side.name} {event.last_qty} @ {fill}")
            self._schedule_stop_ack(event.ts_event)
        else:
            self.alerts.send(f"FILL exit {event.order_side.name} {event.last_qty} @ {event.last_px}")

    def _schedule_stop_ack(self, ts_fill: int) -> None:
        name = f"stopack-{ts_fill}"
        alert_ns = ts_fill + int(self.config.stop_ack_timeout_secs * 1e9)
        if name not in self.clock.timer_names and alert_ns > self.clock.timestamp_ns():
            self.clock.set_time_alert_ns(name, alert_ns, lambda _e: self._guard_check())

    def _submit_protective_stop(self, fill: float, qty) -> None:
        stop_px = fill - self.dir * self.stop_dist
        stop = self.order_factory.stop_market(
            instrument_id=self.config.instrument_id,
            order_side=OrderSide.SELL if self.dir > 0 else OrderSide.BUY,
            quantity=qty,
            trigger_price=self.instrument.make_price(stop_px),
            time_in_force=TimeInForce.GTC,
            reduce_only=True,
        )
        self._stop_ids.add(stop.client_order_id)
        self.submit_order(stop)

    def on_order_accepted(self, event: OrderAccepted) -> None:
        if event.client_order_id in self._stop_ids:
            self.guard.stop_accepted()

    def on_order_rejected(self, event: OrderRejected) -> None:
        self.alerts.send(f"ORDER REJECTED {event.client_order_id}: {event.reason}")
        if event.client_order_id in self._stop_ids:
            self._breach(Breach("stop_rejected", str(event.reason), halt=False))

    def on_order_denied(self, event: OrderDenied) -> None:
        self.alerts.send(f"ORDER DENIED {event.client_order_id}: {event.reason}")
        if event.client_order_id in self._stop_ids:
            self._breach(Breach("stop_denied", str(event.reason), halt=False))

    def on_position_closed(self, event: PositionClosed) -> None:
        self.cancel_all_orders(self.config.instrument_id)   # drop a leftover stop
        self.guard.stop_accepted()
        t = self._open_trade
        if t is not None:
            t.exit_px = float(event.avg_px_close)
            t.pnl = float(event.realized_pnl.as_double())
            self.trades.append(t)
            self._open_trade = None
        self.alerts.send(f"CLOSED {event.instrument_id} realized PnL {event.realized_pnl}")
        self._guard_check()

    # ------------------------------------------------------------------ risk guard plumbing
    def _net_position(self) -> float:
        net = 0.0
        for p in self.cache.positions_open(instrument_id=self.config.instrument_id):
            net += float(p.signed_qty)
        return net

    def _has_exposure(self) -> bool:
        return (self._net_position() != 0
                or bool(self.cache.orders_open(instrument_id=self.config.instrument_id)))

    def _guard_check(self) -> None:
        if self.instrument is None:
            return
        now = self.clock.utc_now()
        now_ny = pd.Timestamp(now).tz_convert(NY)
        flatten_at = self.flatten_t if self.day == now_ny.date() else self.regular_flatten
        breach = self.guard.check(now_ns=self.clock.timestamp_ns(), now_ny=now_ny.time(),
                                  flatten_at=flatten_at, session_open=self.open_t,
                                  equity_now=self._equity_now(), has_exposure=self._has_exposure())
        if breach is not None:
            self._breach(breach)

    def _breach(self, breach: Breach) -> None:
        self.breaches.append(breach)
        self.log.warning(f"RISK {breach.rule}: {breach.detail}")
        self.alerts.send(f"RISK {breach.rule}: {breach.detail} -> flatten"
                         + (" and HALT" if breach.halt else ""))
        if breach.halt and not self.guard.halted:
            self.guard.halt(breach.rule)
        self.flatten(breach.rule)

    def _on_flatten_alert(self, _event) -> None:
        self.flattened = True
        if self._has_exposure():
            self.flatten("hard time stop (timer)")

    def _on_daily_exit(self, _event) -> None:
        if self._has_exposure():
            self.flatten("daily exit")
        self.alerts.send("daily exit: shutting down for restart / contract roll")
        signal.raise_signal(signal.SIGINT)

    def _reconcile_on_start(self) -> None:
        net = self._net_position()
        action = self.guard.startup_action(net)
        if action is None:
            return
        self.alerts.send(f"UNEXPECTED position {net} in {self.config.instrument_id} at startup "
                         f"-> {action}")
        if action == "flatten":
            self.flatten("unexpected position at startup")

    def flatten(self, reason: str) -> None:
        """Cancel every working order and close every open position on the instrument."""
        iid = self.config.instrument_id
        self.cancel_all_orders(iid)
        positions = self.cache.positions_open(instrument_id=iid)
        if not positions:
            return
        if all(p.strategy_id == self.id for p in positions):
            self.close_all_positions(iid, tags=[reason[:30]])
        else:                                               # external / other strategy
            net = sum(float(p.signed_qty) for p in positions)
            if net != 0:
                self.submit_order(self.order_factory.market(
                    instrument_id=iid,
                    order_side=OrderSide.SELL if net > 0 else OrderSide.BUY,
                    quantity=self.instrument.make_qty(abs(net)),
                    time_in_force=TimeInForce.IOC,
                ))
        if self._open_trade is not None and not self._open_trade.exit_reason:
            self._open_trade.exit_reason = reason
        self.log.info(f"Flatten: {reason}")
