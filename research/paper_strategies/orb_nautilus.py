"""NautilusTrader version of the n-minute Opening Range Breakout, for one instrument.

Same rules as orb_stocks_in_play.py (Zarattini, Barbon & Aziz 2024), written as a live-ready
Nautilus Strategy so the identical code runs in a backtest, the sandbox (paper) and live
through Interactive Brokers.

It trades ONE instrument, like the authors' earlier QQQ/TQQQ study. The "Stocks in Play"
step, scanning every US stock for the top 20 by Relative Volume at 9:35, is a separate
scanner job: run it, then start one of these strategies per selected stock. For CME futures,
point it at MES/ES or MNQ/NQ, ideally 1-minute bars from Databento.

Rules
  * Opening range = first `or_minutes` of the session (default 9:30-9:35 New York).
  * Bullish first candle -> buy-stop at the range high; bearish -> sell-stop at the range low;
    doji -> no trade. Optional Relative Volume filter on the opening-range volume.
  * On fill: protective stop at `stop_atr_frac` x 14-day ATR from the fill price.
  * Everything is cancelled and flattened at `flatten_time` (default 15:59).
  * Size: risk `risk_per_trade` of account equity, capped at `max_leverage` x equity notional.
"""
from __future__ import annotations

import math
from collections import deque
from datetime import time

import pandas as pd

from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.events import OrderFilled, PositionClosed
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Currency
from nautilus_trader.trading.strategy import Strategy

NY = "America/New_York"


class ORBConfig(StrategyConfig, frozen=True):
    instrument_id: InstrumentId
    bar_type: BarType                 # 1-minute bars
    bar_minutes: int = 1
    or_minutes: int = 5
    session_open: str = "09:30"       # New York time; RTH for US stocks and CME equity futures
    session_close: str = "16:00"
    flatten_time: str = "15:59"
    lookback_days: int = 14
    stop_atr_frac: float = 0.10
    risk_per_trade: float = 0.01
    max_leverage: float = 4.0
    min_rel_volume: float = 0.0       # set 1.0 to require above-average opening-range volume
    account_currency: str = "USD"


def _t(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


class ORBStrategy(Strategy):
    def __init__(self, config: ORBConfig) -> None:
        super().__init__(config)
        self.instrument = None
        self.open_t, self.close_t = _t(config.session_open), _t(config.session_close)
        self.flatten_t = _t(config.flatten_time)
        self.or_end = (pd.Timestamp(f"2000-01-01 {config.session_open}")
                       + pd.Timedelta(minutes=config.or_minutes)).time()
        self.true_ranges: deque[float] = deque(maxlen=config.lookback_days)
        self.or_volumes: deque[float] = deque(maxlen=config.lookback_days)
        self.prev_close: float | None = None
        self._reset_day(None)

    # ------------------------------------------------------------------ lifecycle
    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"Instrument {self.config.instrument_id} not found")
            self.stop()
            return
        self.subscribe_bars(self.config.bar_type)

    def on_stop(self) -> None:
        self.cancel_all_orders(self.config.instrument_id)
        self.close_all_positions(self.config.instrument_id)

    # ------------------------------------------------------------------ daily state
    def _reset_day(self, day) -> None:
        self.day = day
        self.d_high = self.d_low = self.d_close = None
        self.or_open = self.or_high = self.or_low = self.or_close = None
        self.or_volume = 0.0
        self.or_done = False
        self.flattened = False
        self.entry_order_id = None
        self.stop_dist = None
        self.direction = 0

    def _roll_day(self, new_day) -> None:
        """Close out yesterday's stats (true range, opening-range volume) then reset."""
        if self.d_high is not None:
            pc = self.prev_close if self.prev_close is not None else self.d_close
            tr = max(self.d_high - self.d_low, abs(self.d_high - pc), abs(self.d_low - pc))
            self.true_ranges.append(tr)
            self.or_volumes.append(self.or_volume)
            self.prev_close = self.d_close
        self._reset_day(new_day)

    # ------------------------------------------------------------------ bars
    def on_bar(self, bar: Bar) -> None:
        end = pd.Timestamp(bar.ts_event, unit="ns", tz="UTC").tz_convert(NY)
        start = end - pd.Timedelta(minutes=self.config.bar_minutes)
        if start.date() != self.day:
            self._roll_day(start.date())
        if not (self.open_t <= start.time() < self.close_t):
            return                                         # ignore pre/post market

        h, l, c = float(bar.high), float(bar.low), float(bar.close)
        self.d_high = h if self.d_high is None else max(self.d_high, h)
        self.d_low = l if self.d_low is None else min(self.d_low, l)
        self.d_close = c

        if start.time() < self.or_end:                     # still inside the opening range
            if self.or_open is None:
                self.or_open = float(bar.open)
            self.or_high = h if self.or_high is None else max(self.or_high, h)
            self.or_low = l if self.or_low is None else min(self.or_low, l)
            self.or_close = c
            self.or_volume += float(bar.volume)
            if end.time() >= self.or_end and not self.or_done:
                self.or_done = True
                self._on_opening_range()
            return

        if end.time() >= self.flatten_t and not self.flattened:
            self.flattened = True
            self.cancel_all_orders(self.config.instrument_id)
            self.close_all_positions(self.config.instrument_id)

    def _equity(self) -> float:
        account = self.portfolio.account(self.config.instrument_id.venue)
        bal = account.balance_total(Currency.from_str(self.config.account_currency))
        return float(bal.as_double()) if bal is not None else 0.0

    def _on_opening_range(self) -> None:
        cfg = self.config
        if len(self.true_ranges) < cfg.lookback_days:
            self.log.info(f"Warming up ATR ({len(self.true_ranges)}/{cfg.lookback_days} days)")
            return
        if self.or_close == self.or_open:
            return                                         # doji: no trade
        self.direction = 1 if self.or_close > self.or_open else -1
        if cfg.min_rel_volume > 0:
            avg = sum(self.or_volumes) / len(self.or_volumes)
            rel = self.or_volume / avg if avg > 0 else 0.0
            if rel < cfg.min_rel_volume:
                self.log.info(f"Relative volume {rel:.2f} < {cfg.min_rel_volume}: no trade")
                return

        atr = sum(self.true_ranges) / len(self.true_ranges)
        self.stop_dist = cfg.stop_atr_frac * atr
        level = self.or_high if self.direction > 0 else self.or_low
        mult = float(self.instrument.multiplier)
        equity = self._equity()
        qty = math.floor(min(cfg.risk_per_trade * equity / (self.stop_dist * mult),
                             cfg.max_leverage * equity / (level * mult)))
        if qty < 1:
            self.log.warning("Position size < 1 unit: account too small for this stop distance")
            return
        order = self.order_factory.stop_market(
            instrument_id=cfg.instrument_id,
            order_side=OrderSide.BUY if self.direction > 0 else OrderSide.SELL,
            quantity=self.instrument.make_qty(qty),
            trigger_price=self.instrument.make_price(level),
            time_in_force=TimeInForce.GTC,                 # cancelled by us at flatten_time
        )
        self.entry_order_id = order.client_order_id
        self.submit_order(order)
        self.log.info(f"{'BUY' if self.direction > 0 else 'SELL'} stop {qty} @ {level:.2f}, "
                      f"ATR={atr:.2f}, stop distance={self.stop_dist:.2f}")

    # ------------------------------------------------------------------ fills
    def on_order_filled(self, event: OrderFilled) -> None:
        if event.client_order_id != self.entry_order_id:
            return
        fill = float(event.last_px)
        stop_px = fill - self.direction * self.stop_dist
        stop = self.order_factory.stop_market(
            instrument_id=self.config.instrument_id,
            order_side=OrderSide.SELL if self.direction > 0 else OrderSide.BUY,
            quantity=event.last_qty,
            trigger_price=self.instrument.make_price(stop_px),
            time_in_force=TimeInForce.GTC,
            reduce_only=True,
        )
        self.submit_order(stop)

    def on_position_closed(self, event: PositionClosed) -> None:
        self.cancel_all_orders(self.config.instrument_id)   # drop a leftover stop, if any
        self.log.info(f"Position closed, realized PnL {event.realized_pnl}")
