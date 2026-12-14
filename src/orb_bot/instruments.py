"""MES instrument definitions and bar helpers.

Instrument IDs (decision, see README "Instrument IDs"): both adapters use the ISO MIC venue
``XCME``. Databento's ``use_exchange_as_venue=True`` (the default) names CME Globex futures
``MESZ6.XCME``; the IB adapter with ``symbology_method=IB_SIMPLIFIED`` and
``convert_exchange_to_mic_venue=True`` names the same contract ``MESZ6.XCME``. So market data
from Databento and orders routed to IB refer to one instrument ID.

Backtests on Databento's continuous series (``MES.v.0``) use the synthetic ID ``MES.XCME``.
"""
from __future__ import annotations

from decimal import Decimal

import pandas as pd

from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import AssetClass
from nautilus_trader.model.identifiers import InstrumentId, Symbol
from nautilus_trader.model.instruments import FuturesContract
from nautilus_trader.model.objects import Price, Quantity

MES_MULTIPLIER = 5
MES_TICK = Decimal("0.25")


def mes_contract(symbol: str = "MES", venue: str = "XCME",
                 expiration: str = "2099-12-18") -> FuturesContract:
    exp = pd.Timestamp(expiration, tz="UTC").value
    return FuturesContract(
        instrument_id=InstrumentId.from_str(f"{symbol}.{venue}"),
        raw_symbol=Symbol(symbol),
        asset_class=AssetClass.INDEX,
        currency=USD,
        price_precision=2,
        price_increment=Price(MES_TICK, 2),
        multiplier=Quantity.from_int(MES_MULTIPLIER),
        lot_size=Quantity.from_int(1),
        underlying="ES",
        activation_ns=pd.Timestamp("2019-01-01", tz="UTC").value,
        expiration_ns=exp,
        ts_event=0,
        ts_init=0,
        margin_init=Decimal("0.08"),     # ~ CME initial margin as a share of notional
        margin_maint=Decimal("0.07"),
        maker_fee=Decimal(0),
        taker_fee=Decimal(0),
        exchange="XCME",
    )


def minute_bar_type(instrument_id: InstrumentId) -> BarType:
    return BarType.from_str(f"{instrument_id}-1-MINUTE-LAST-EXTERNAL")


def to_nautilus_bars(df: pd.DataFrame, bar_type: BarType, instrument) -> list[Bar]:
    """DataFrame (UTC index = bar CLOSE time; open/high/low/close/volume) -> Bars.
    Built directly because BarDataWrangler rejects pandas 3's read-only arrays."""
    ts = df.index.as_unit("ns").asi8
    cols = [df[c].to_numpy(dtype=float) for c in ("open", "high", "low", "close", "volume")]
    mp, mq = instrument.make_price, instrument.make_qty
    return [Bar(bar_type, mp(o), mp(h), mp(l), mp(c), mq(v), int(t), int(t))
            for o, h, l, c, v, t in zip(*cols, ts)]
