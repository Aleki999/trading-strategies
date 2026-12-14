"""Databento historical MES 1-minute bars -> Nautilus Parquet catalog, with a cost check first.

    export DATABENTO_API_KEY=db-...
    python -m orb_bot.data --start 2023-01-01 --budget 20          # asks before spending
    python -m orb_bot.data --start 2019-01-01 --budget 20 --yes    # no prompt
    python -m orb_bot.data --start 2023-01-01 --cost-only          # just print the price

* Symbology: Databento continuous ``MES.v.0`` (front month by volume; rolls are handled by
  Databento's daily mapping). Stored as the synthetic instrument ``MES.XCME``.
* ``metadata.get_cost`` runs first; the download is refused when the cost exceeds ``--budget``.
* Databento ``ohlcv-1m`` stamps bars at the interval OPEN; Nautilus bars are stamped at the
  CLOSE, so one minute is added to ``ts_event``.
* Raw DBN files go to ``data/`` and the catalog to ``catalog/`` (both git-ignored).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import pandas as pd

DATASET = "GLBX.MDP3"
SCHEMA = "ohlcv-1m"
CONTINUOUS = "MES.v.0"


def dataset_end(client) -> str:
    rng = client.metadata.get_dataset_range(dataset=DATASET)
    return str(rng.get("schema", {}).get(SCHEMA, {}).get("end") or rng["end"])


def check_cost(client, start: str, end: str, symbol: str = CONTINUOUS) -> float:
    return float(client.metadata.get_cost(dataset=DATASET, symbols=[symbol], schema=SCHEMA,
                                          start=start, end=end, stype_in="continuous"))


def dbn_to_frame(store) -> pd.DataFrame:
    df = store.to_df(price_type="float", pretty_ts=True, map_symbols=False)
    df = df[["open", "high", "low", "close", "volume"]].astype(float)
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    df.index = idx + pd.Timedelta(minutes=1)                # OPEN stamp -> CLOSE stamp
    return df[~df.index.duplicated(keep="last")].sort_index()


def write_catalog(df: pd.DataFrame, catalog_path: str) -> int:
    from nautilus_trader.persistence.catalog import ParquetDataCatalog

    from orb_bot.instruments import mes_contract, minute_bar_type, to_nautilus_bars
    instrument = mes_contract()
    bars = to_nautilus_bars(df, minute_bar_type(instrument.id), instrument)
    Path(catalog_path).mkdir(parents=True, exist_ok=True)
    catalog = ParquetDataCatalog(catalog_path)
    catalog.write_data([instrument])
    catalog.write_data(bars)
    return len(bars)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Download MES 1-min bars from Databento")
    p.add_argument("--start", default="2019-01-01")
    p.add_argument("--end", default=None, help="default: latest available")
    p.add_argument("--budget", type=float, default=20.0, help="max USD to spend (default 20)")
    p.add_argument("--catalog", default="catalog")
    p.add_argument("--raw-dir", default="data")
    p.add_argument("--cost-only", action="store_true")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    a = p.parse_args(argv)

    key = os.environ.get("DATABENTO_API_KEY", "").strip()
    if not key:
        print("DATABENTO_API_KEY is not set (see README: 'Databento key').", file=sys.stderr)
        return 2
    import databento as db
    client = db.Historical(key)
    end = a.end or dataset_end(client)
    cost = check_cost(client, a.start, end)
    print(f"Databento {DATASET} {SCHEMA} {CONTINUOUS} {a.start} -> {end}: estimated cost ${cost:,.2f} "
          f"(budget ${a.budget:,.2f})")
    if a.cost_only:
        return 0
    if cost > a.budget:
        print("Refusing: cost exceeds budget. Narrow the date range or raise --budget.",
              file=sys.stderr)
        return 3
    if cost > 0 and not a.yes:
        if input("Proceed with download? [y/N] ").strip().lower() != "y":
            print("Aborted.")
            return 1
    Path(a.raw_dir).mkdir(parents=True, exist_ok=True)
    raw = Path(a.raw_dir) / f"MES_v0_{SCHEMA}_{a.start}_{str(end)[:10]}.dbn.zst"
    store = client.timeseries.get_range(dataset=DATASET, symbols=[CONTINUOUS], schema=SCHEMA,
                                        start=a.start, end=end, stype_in="continuous", path=raw)
    df = dbn_to_frame(store)
    n = write_catalog(df, a.catalog)
    print(f"Wrote {n:,} bars ({df.index[0]} -> {df.index[-1]}) to catalog {a.catalog!r}; raw file {raw}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
