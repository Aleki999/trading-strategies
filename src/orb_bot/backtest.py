"""Backtest runner (Nautilus BacktestEngine).

    python -m orb_bot.backtest --synthetic            # random-walk bars, no data needed
    python -m orb_bot.backtest                        # MES bars from the Parquet catalog
    python -m orb_bot.backtest --start 2024-01-01 --end 2024-12-31

Costs: ``commission_per_side`` USD per contract per side (IBKR commission + CME exchange fee +
NFA fee, see README) and ``slippage_ticks_stop`` ticks of adverse slippage on every stop fill
(entries and protective stops); ``slippage_ticks_market`` on the 15:59 market exit (default 0).
"""
from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from decimal import Decimal

import numpy as np
import pandas as pd

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.backtest.models import FillModel, PerContractFeeModel
from nautilus_trader.config import LoggingConfig, RiskEngineConfig
from nautilus_trader.model.book import OrderBook
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import BookOrder
from nautilus_trader.model.enums import (AccountType, BookType, OmsType, OrderSide, OrderType)
from nautilus_trader.model.identifiers import TraderId, Venue
from nautilus_trader.model.objects import Money, Quantity

from orb_bot.config import Settings, load_settings
from orb_bot.instruments import mes_contract, minute_bar_type, to_nautilus_bars
from orb_bot.strategy import ORBConfig, ORBStrategy

STOP_TYPES = {OrderType.STOP_MARKET}


class SlippageFillModel(FillModel):
    """Fill stop-market orders ``stop_ticks`` worse than the trigger/market price and plain
    market orders ``market_ticks`` worse. Other order types use the default behaviour."""

    def __init__(self, stop_ticks: int = 1, market_ticks: int = 0) -> None:
        super().__init__()
        self.stop_ticks = stop_ticks
        self.market_ticks = market_ticks

    def get_orderbook_for_fill_simulation(self, instrument, order, best_bid, best_ask):
        if order.order_type in STOP_TYPES:
            ticks = self.stop_ticks
        elif order.order_type == OrderType.MARKET:
            ticks = self.market_ticks
        else:
            return None
        if ticks <= 0:
            return None
        off = instrument.price_increment.as_double() * ticks
        bid, ask = best_bid.as_double(), best_ask.as_double()
        if order.order_type in STOP_TYPES:
            # Bar execution replays O/H/L/C, so "best" is the bar extreme, not the price at
            # which the 1-minute path crossed the trigger. Assume a continuous path and fill
            # `ticks` beyond the trigger price.
            bid = ask = order.trigger_price.as_double()
        book = OrderBook(instrument_id=instrument.id, book_type=BookType.L2_MBP)
        size = Quantity(1_000_000, instrument.size_precision)
        book.add(BookOrder(OrderSide.BUY, instrument.make_price(bid - off), size, 1), 0, 0)
        book.add(BookOrder(OrderSide.SELL, instrument.make_price(ask + off), size, 2), 0, 0)
        return book


@dataclass
class BacktestResult:
    stats: dict
    trades: pd.DataFrame
    strategy: ORBStrategy
    open_orders_after: int
    open_positions_after: int
    orders: list
    positions: list


def strategy_config(settings: Settings, instrument_id, bar_type, **overrides) -> ORBConfig:
    s = settings
    kw = dict(
        instrument_id=instrument_id, bar_type=bar_type, or_minutes=s.or_minutes,
        session_open=s.session_open, session_close=s.session_close, flatten_time=s.flatten_time,
        lookback_days=s.lookback_days, stop_atr_frac=s.stop_atr_frac,
        risk_per_trade=s.risk_per_trade, max_leverage=s.max_leverage,
        min_rel_volume=s.min_rel_volume, max_daily_loss_pct=s.max_daily_loss_pct,
        max_order_qty=s.max_order_qty, max_position_qty=s.max_position_qty,
        stop_ack_timeout_secs=s.stop_ack_timeout_secs, halt_file=s.halt_file,
        equity_fallback=s.equity_fallback,
        extra_early_closes={k.isoformat(): v.strftime("%H:%M")
                            for k, v in s.extra_early_closes.items()} or None,
    )
    kw.update(overrides)
    return ORBConfig(**kw)


def run_backtest(bars_df: pd.DataFrame | None = None, *, bars=None, instrument=None,
                 settings: Settings | None = None, starting_equity: float | None = None,
                 commission_per_side: float | None = None, stop_slippage_ticks: int | None = None,
                 market_slippage_ticks: int | None = None, strategy_cls=ORBStrategy,
                 log_level: str = "ERROR", **strategy_overrides) -> BacktestResult:
    s = settings or Settings(mode="backtest")
    instrument = instrument or mes_contract()
    bar_type = minute_bar_type(instrument.id)
    if bars is None:
        bars = to_nautilus_bars(bars_df, bar_type, instrument)
    equity0 = s.starting_equity if starting_equity is None else starting_equity
    commission = s.commission_per_side if commission_per_side is None else commission_per_side
    stop_ticks = s.slippage_ticks_stop if stop_slippage_ticks is None else stop_slippage_ticks
    mkt_ticks = s.slippage_ticks_market if market_slippage_ticks is None else market_slippage_ticks

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("BACKTESTER-001"),
        logging=LoggingConfig(log_level=log_level, bypass_logging=log_level == "OFF"),
        risk_engine=RiskEngineConfig(bypass=False)))
    venue = instrument.id.venue
    engine.add_venue(
        venue=venue, oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
        base_currency=USD, starting_balances=[Money(equity0, USD)],
        default_leverage=Decimal(10),
        fill_model=SlippageFillModel(stop_ticks, mkt_ticks),
        fee_model=PerContractFeeModel(Money(commission, USD)),
        bar_execution=True,
    )
    engine.add_instrument(instrument)
    engine.add_data(bars)
    cfg = strategy_config(s, instrument.id, bar_type, **strategy_overrides)
    strat = strategy_cls(cfg)
    engine.add_strategy(strat)
    engine.run()

    open_orders = len(engine.cache.orders_open())
    open_positions = len(engine.cache.positions_open())
    all_orders = list(engine.cache.orders())
    all_positions = list(engine.cache.positions())
    account = engine.trader.generate_account_report(venue)
    trades = pd.DataFrame([dict(day=t.day, dir=t.direction, qty=t.qty, entry=t.entry_px,
                                exit=t.exit_px, stop_dist=t.stop_dist, r=t.r_multiple,
                                pnl=t.pnl, reason=t.exit_reason) for t in strat.trades])
    fills = engine.trader.generate_order_fills_report()
    stats = summarize(trades, account, equity0, len(fills), commission)
    engine.dispose()
    return BacktestResult(stats, trades, strat, open_orders, open_positions, all_orders,
                          all_positions)


def summarize(trades: pd.DataFrame, account: pd.DataFrame, equity0: float, n_fills: int,
              commission: float) -> dict:
    out: dict = {"trades": len(trades), "fills": n_fills}
    if account is not None and len(account):
        bal = account["total"].astype(float)
        bal.index = pd.to_datetime(bal.index)
        daily = bal.groupby(bal.index.tz_convert("America/New_York").date).last()
        daily = pd.concat([pd.Series([equity0]), pd.Series(daily.values)], ignore_index=True)
        rets = daily.pct_change().dropna()
        end = float(daily.iloc[-1])
        out.update(start_equity=equity0, end_equity=end, total_return=end / equity0 - 1,
                   max_drawdown=float((daily / daily.cummax() - 1).min()))
    if len(trades):
        r = trades["r"].astype(float)
        pnl = trades["pnl"].astype(float)
        days = pd.to_datetime(trades["day"])
        years = max((days.max() - days.min()).days / 365.25, 1 / 365.25)
        out.update(
            win_rate=float((pnl > 0).mean()), mean_r=float(r.mean()),
            r_stderr=float(r.std(ddof=1) / math.sqrt(len(r))) if len(r) > 1 else float("nan"),
            net_pnl=float(pnl.sum()), avg_contracts=float(trades["qty"].mean()),
            commissions_est=float(2 * trades["qty"].sum() * commission),
            cagr=(out.get("end_equity", equity0) / equity0) ** (1 / years) - 1 if years >= 0.5 else float("nan"),
        )
        # Sharpe on daily account returns (rf = 0, as in the paper)
    if account is not None and len(account) and len(trades):
        out["sharpe_daily_ann"] = float(rets.mean() / rets.std(ddof=1) * np.sqrt(252)) if rets.std(ddof=1) > 0 else float("nan")
    return out


def print_stats(stats: dict, title: str) -> None:
    pct = {"total_return", "max_drawdown", "win_rate", "cagr"}
    print(f"\n=== {title} ===")
    for k, v in stats.items():
        if isinstance(v, float):
            print(f"  {k:<18} {v:.2%}" if k in pct else f"  {k:<18} {v:,.4f}")
        else:
            print(f"  {k:<18} {v}")


def load_catalog_bars(catalog_path: str, start: str | None, end: str | None):
    from nautilus_trader.persistence.catalog import ParquetDataCatalog
    catalog = ParquetDataCatalog(catalog_path)
    instruments = [i for i in catalog.instruments() if str(i.id) == "MES.XCME"]
    if not instruments:
        raise SystemExit(f"No MES.XCME instrument in catalog {catalog_path!r}. "
                         "Run: python -m orb_bot.data --start 2023-01-01 --budget 20")
    instrument = instruments[0]
    bars = catalog.bars(bar_types=[str(minute_bar_type(instrument.id))], start=start, end=end)
    if not bars:
        raise SystemExit("No bars in catalog for that range.")
    return instrument, bars


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="ORB MES backtest")
    p.add_argument("--synthetic", action="store_true", help="random-walk bars (no data needed)")
    p.add_argument("--days", type=int, default=500, help="synthetic trading days")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--catalog", default=None)
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--config", default=None, help="optional YAML settings file")
    p.add_argument("--log-level", default="ERROR")
    a = p.parse_args(argv)
    s = load_settings(a.config, mode="backtest")
    if a.synthetic:
        from orb_bot.synthetic import random_walk_bars
        df = random_walk_bars(days=a.days, seed=a.seed)
        res = run_backtest(df, settings=s, log_level=a.log_level)
        title = f"SYNTHETIC random walk, {a.days} days (meaningless P&L; code check only)"
    else:
        instrument, bars = load_catalog_bars(a.catalog or s.catalog_path, a.start, a.end)
        res = run_backtest(bars=bars, instrument=instrument, settings=s, log_level=a.log_level)
        title = f"MES {pd.Timestamp(bars[0].ts_event, tz='UTC').date()} -> " \
                f"{pd.Timestamp(bars[-1].ts_event, tz='UTC').date()}"
    title += (f" | costs ${s.commission_per_side}/side/contract, "
              f"{s.slippage_ticks_stop} tick stop slippage")
    print_stats(res.stats, title)
    print(f"  open orders after  {res.open_orders_after}\n  open positions after {res.open_positions_after}")
    if len(res.trades):
        print("\nexit reasons:", res.trades["reason"].replace("", "stop").value_counts().to_dict())


if __name__ == "__main__":
    main()
