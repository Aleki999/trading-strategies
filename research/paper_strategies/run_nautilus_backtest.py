"""Backtest ORBStrategy inside NautilusTrader's engine on synthetic 1-minute bars.

    python run_nautilus_backtest.py

Swap `synthetic_minute_bars()` for real bars (e.g. Databento ohlcv-1m via the Nautilus
Databento loader) to test for real. Same strategy class goes to paper/live unchanged.
"""
from decimal import Decimal

import numpy as np
import pandas as pd

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.identifiers import TraderId, Venue
from nautilus_trader.model.objects import Money
from nautilus_trader.test_kit.providers import TestInstrumentProvider

from orb_nautilus import ORBConfig, ORBStrategy


def synthetic_minute_bars(days: int = 60, seed: int = 3) -> pd.DataFrame:
    """Random-walk 1-minute RTH bars indexed by bar CLOSE time in UTC (Nautilus convention)."""
    rng = np.random.default_rng(seed)
    mins = pd.timedelta_range("9:31:00", "16:00:00", freq="1min")
    frames, px = [], 400.0
    for d in pd.bdate_range("2024-01-02", periods=days):
        path = px * np.cumprod(1 + rng.normal(0, 0.012 / np.sqrt(2340), 2340)).reshape(390, 6)
        o = np.r_[px, path[:-1, -1]]
        frames.append(pd.DataFrame({
            "open": o, "high": np.maximum(path.max(1), o), "low": np.minimum(path.min(1), o),
            "close": path[:, -1], "volume": rng.lognormal(9, 0.4, 390).round()},
            index=pd.DatetimeIndex(d + mins).tz_localize("America/New_York").tz_convert("UTC")))
        px = path[-1, -1]
    return pd.concat(frames)


def to_nautilus_bars(df: pd.DataFrame, bar_type: BarType, instrument) -> list[Bar]:
    """DataFrame (UTC index = bar close time; open/high/low/close/volume) -> Nautilus Bars.
    Built directly because Nautilus's BarDataWrangler rejects pandas 3's read-only arrays."""
    ts = df.index.as_unit("ns").asi8
    cols = [df[c].to_numpy(dtype=float) for c in ("open", "high", "low", "close", "volume")]
    return [Bar(bar_type, instrument.make_price(o), instrument.make_price(h), instrument.make_price(l),
                instrument.make_price(c), instrument.make_qty(v), int(t), int(t))
            for o, h, l, c, v, t in zip(*cols, ts)]


def main():
    instrument = TestInstrumentProvider.equity("QQQ", "XNAS")
    bar_type = BarType.from_str("QQQ.XNAS-1-MINUTE-LAST-EXTERNAL")
    bars = to_nautilus_bars(synthetic_minute_bars(), bar_type, instrument)

    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId("BACKTESTER-001"),
                                                 logging=LoggingConfig(log_level="ERROR")))
    engine.add_venue(venue=Venue("XNAS"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
                     base_currency=USD, starting_balances=[Money(25_000, USD)],
                     default_leverage=Decimal(4))
    engine.add_instrument(instrument)
    engine.add_data(bars)
    engine.add_strategy(ORBStrategy(ORBConfig(instrument_id=instrument.id, bar_type=bar_type)))
    engine.run()

    fills = engine.trader.generate_order_fills_report()
    positions = engine.trader.generate_positions_report()
    account = engine.trader.generate_account_report(Venue("XNAS"))
    print(f"orders filled: {len(fills)}   round trips: {len(positions)}")
    if len(positions):
        pnl = positions["realized_pnl"].astype(str).str.split(" ").str[0].astype(float)
        print(f"realized PnL: {pnl.sum():,.2f} USD   win rate: {(pnl > 0).mean():.0%}")
    print(f"ending balance: {account['total'].iloc[-1]}")
    engine.dispose()


if __name__ == "__main__":
    main()
