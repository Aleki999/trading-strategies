"""Build and run the Nautilus TradingNode for sandbox / ib_paper / live.

    python -m orb_bot.node                     # mode from TRADING_MODE (default ib_paper)
    python -m orb_bot.node --mode sandbox      # Databento live data, simulated fills

| mode     | data            | execution                         |
|----------|-----------------|-----------------------------------|
| sandbox  | Databento live  | Nautilus SandboxExecutionClient   |
| ib_paper | Databento live  | IB Gateway paper (port 4002)      |
| live     | Databento live  | IB Gateway live (4001) - LOCKED   |

Instrument IDs: Databento (use_exchange_as_venue=True) and IB (IB_SIMPLIFIED symbology with
convert_exchange_to_mic_venue=True) both name the contract e.g. ``MESZ6.XCME``.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date
from pathlib import Path

from orb_bot import calendar as cal
from orb_bot.config import ConfigError, Settings, load_settings

log = logging.getLogger("orb_bot.node")


def contract_for(settings: Settings, today: date | None = None) -> str:
    if settings.contract:
        return settings.contract
    return cal.front_symbol(today or date.today(), settings.root_symbol, settings.roll_days_before)


def build_node(settings: Settings, today: date | None = None):
    from nautilus_trader.adapters.databento.config import DatabentoDataClientConfig
    from nautilus_trader.adapters.databento.factories import DatabentoLiveDataClientFactory
    from nautilus_trader.config import (LiveExecEngineConfig, LoggingConfig, RoutingConfig,
                                        TradingNodeConfig)
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.identifiers import InstrumentId, TraderId

    from orb_bot.backtest import strategy_config
    from orb_bot.instruments import minute_bar_type
    from orb_bot.strategy import ORBStrategy

    s = settings
    if s.mode == "backtest":
        raise ConfigError("Use `python -m orb_bot.backtest` for backtests")
    if not s.databento_api_key:
        raise ConfigError("DATABENTO_API_KEY is required for live data")

    symbol = contract_for(s, today)
    instrument_id = InstrumentId.from_str(f"{symbol}.{s.venue}")
    bar_type = minute_bar_type(instrument_id)

    data_clients = {"DATABENTO": DatabentoDataClientConfig(
        api_key=s.databento_api_key,
        use_exchange_as_venue=True,
        bars_timestamp_on_close=True,
        instrument_ids=[instrument_id],
    )}
    exec_clients: dict = {}
    exec_factories: dict = {}
    account_venue = None
    equity_fallback = None

    if s.mode == "sandbox":
        from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
        from nautilus_trader.adapters.sandbox.factory import SandboxLiveExecClientFactory
        exec_clients["SANDBOX"] = SandboxExecutionClientConfig(
            venue=s.venue, starting_balances=[f"{s.starting_equity:.2f} USD"],
            base_currency="USD", oms_type="NETTING", account_type="MARGIN",
            bar_execution=True)
        exec_factories["SANDBOX"] = SandboxLiveExecClientFactory
        equity_fallback = s.equity_fallback
    else:  # ib_paper / live (live already validated by load_settings)
        from nautilus_trader.adapters.interactive_brokers.common import IB
        from nautilus_trader.adapters.interactive_brokers.config import (
            InteractiveBrokersExecClientConfig, InteractiveBrokersInstrumentProviderConfig,
            SymbologyMethod)
        from nautilus_trader.adapters.interactive_brokers.factories import (
            InteractiveBrokersLiveExecClientFactory)
        if not s.ib_account_id:
            raise ConfigError("IB_ACCOUNT_ID is required for ib_paper / live")
        provider = InteractiveBrokersInstrumentProviderConfig(
            symbology_method=SymbologyMethod.IB_SIMPLIFIED,
            convert_exchange_to_mic_venue=True,
            symbol_to_mic_venue={s.root_symbol: s.venue},
            load_ids=frozenset([instrument_id]),
        )
        exec_clients[IB] = InteractiveBrokersExecClientConfig(
            ibg_host=s.ib_host, ibg_port=s.port, ibg_client_id=s.ib_client_id,
            account_id=s.ib_account_id, instrument_provider=provider,
            routing=RoutingConfig(default=True),
        )
        exec_factories[IB] = InteractiveBrokersLiveExecClientFactory
        account_venue = "INTERACTIVE_BROKERS"

    Path(s.log_dir).mkdir(parents=True, exist_ok=True)
    node_cfg = TradingNodeConfig(
        trader_id=TraderId("ORB-001"),
        logging=LoggingConfig(log_level=s.log_level, log_directory=s.log_dir,
                              log_level_file="DEBUG", log_file_name=f"orb_{s.mode}"),
        exec_engine=LiveExecEngineConfig(reconciliation=True, reconciliation_lookback_mins=1440),
        data_clients=data_clients,
        exec_clients=exec_clients,
        timeout_connection=60.0,
        timeout_reconciliation=30.0,
        timeout_portfolio=10.0,
        timeout_disconnection=10.0,
        timeout_post_stop=5.0,
    )
    node = TradingNode(config=node_cfg)
    strat_cfg = strategy_config(
        s, instrument_id, bar_type,
        account_venue=account_venue, equity_fallback=equity_fallback,
        warmup_days=s.warmup_days, check_roll=not s.contract,
        roll_days_before=s.roll_days_before,
        unexpected_position_action=s.unexpected_position_action,
        guard_interval_secs=s.guard_interval_secs,
        daily_exit_time=s.daily_exit_time or None,
        alert_webhook_url=s.alert_webhook_url, telegram_chat_id=s.telegram_chat_id,
    )
    node.trader.add_strategy(ORBStrategy(strat_cfg))
    node.add_data_client_factory("DATABENTO", DatabentoLiveDataClientFactory)
    for name, factory in exec_factories.items():
        node.add_exec_client_factory(name, factory)
    node.build()
    return node, instrument_id


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run the ORB bot (sandbox / ib_paper / live)")
    p.add_argument("--mode", choices=["sandbox", "ib_paper", "live"], default=None)
    p.add_argument("--config", default=None, help="optional YAML settings file")
    p.add_argument("--dry-run", action="store_true", help="validate settings and exit")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    try:
        s = load_settings(a.config, mode=a.mode)
    except ConfigError as e:
        print(f"CONFIG ERROR: {e}", file=sys.stderr)
        return 2
    symbol = contract_for(s)
    print(f"mode={s.mode} contract={symbol}.{s.venue} ib={s.ib_host}:{s.port} "
          f"account={s.ib_account_id or '-'} halt_file={s.halt_file}")
    if s.mode == "live":
        print("*** LIVE TRADING: REAL MONEY ***")
    if a.dry_run:
        return 0
    try:
        node, _ = build_node(s)
    except ConfigError as e:
        print(f"CONFIG ERROR: {e}", file=sys.stderr)
        return 2
    try:
        node.run()
    except KeyboardInterrupt:
        pass
    finally:
        node.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
