"""Typed settings from environment variables and an optional YAML file.

Precedence: environment variable > YAML file (``ORB_CONFIG`` or ``--config``) > default.
YAML keys are the lower-case field names below; env vars are the upper-case names in
``ENV_NAMES`` (mostly ``ORB_<FIELD>``, plus the names in ``.env.example``).

Live trading lock: ``mode == "live"`` is refused unless ``TRADING_MODE=live`` AND
``LIVE_TRADING_CONFIRMED=true``. ``ib_paper`` additionally refuses the live gateway ports and
any IB account id that is not a paper account (paper ids start with "D", e.g. DU1234567).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields
from datetime import date, time
from pathlib import Path
from typing import Any, Mapping

MODES = ("backtest", "sandbox", "ib_paper", "live")
LIVE_PORTS = {4001, 7496}
PAPER_PORTS = {4002, 7497}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    mode: str = "ib_paper"
    live_trading_confirmed: bool = False

    # --- credentials / connections (env only, never commit) ---
    databento_api_key: str = ""
    ib_host: str = "127.0.0.1"
    ib_port: int | None = None          # default: 4002 paper, 4001 live
    ib_client_id: int = 1
    ib_account_id: str = ""
    alert_webhook_url: str = ""
    telegram_chat_id: str = ""

    # --- instrument ---
    root_symbol: str = "MES"
    venue: str = "XCME"                 # MIC venue: Databento use_exchange_as_venue + IB MIC venues
    roll_days_before: int | None = None  # None = CME standard roll (8 days before expiry)
    contract: str = ""                  # override the auto-selected front contract, e.g. MESZ6

    # --- strategy (paper's settings; do not tune) ---
    or_minutes: int = 5
    session_open: str = "09:30"
    session_close: str = "16:00"
    flatten_time: str = "15:59"
    lookback_days: int = 14
    stop_atr_frac: float = 0.10
    risk_per_trade: float = 0.01
    max_leverage: float = 4.0
    min_rel_volume: float = 0.0
    warmup_days: int = 30               # calendar days of 1-min history requested on start
    equity_fallback: float = 25_000.0   # used only in backtest / sandbox

    # --- risk guard ---
    max_daily_loss_pct: float = 0.02
    max_order_qty: int = 10
    max_position_qty: int = 10
    stop_ack_timeout_secs: float = 5.0
    unexpected_position_action: str = "flatten"  # flatten | halt
    halt_file: str = "HALT"
    guard_interval_secs: float = 5.0    # live timer; backtests use bar + time-alert checks
    daily_exit_time: str = ""           # e.g. "17:05": exit the process once flat so the
                                        # supervisor restarts it on the new front contract

    # --- backtest costs (see README "Costs") ---
    commission_per_side: float = 0.62   # USD per contract per side, all-in
    slippage_ticks_stop: int = 1
    slippage_ticks_market: int = 0
    starting_equity: float = 25_000.0
    catalog_path: str = "catalog"
    log_dir: str = "logs"
    log_level: str = "INFO"

    extra_early_closes: Mapping[date, time] = field(default_factory=dict)

    # ------------------------------------------------------------------ derived
    @property
    def port(self) -> int:
        if self.ib_port is not None:
            return self.ib_port
        return 4001 if self.mode == "live" else 4002

    @property
    def is_live(self) -> bool:
        return self.mode == "live"


ENV_NAMES = {
    "mode": "TRADING_MODE",
    "live_trading_confirmed": "LIVE_TRADING_CONFIRMED",
    "databento_api_key": "DATABENTO_API_KEY",
    "ib_host": "IB_HOST",
    "ib_port": "IB_PORT",
    "ib_client_id": "IB_CLIENT_ID",
    "ib_account_id": "IB_ACCOUNT_ID",
    "alert_webhook_url": "ALERT_WEBHOOK_URL",
    "telegram_chat_id": "TELEGRAM_CHAT_ID",
}


def _clean(raw: str) -> str:
    """Strip a trailing ' # comment' (space before #), as shells and dotenv files allow."""
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip() if not raw.lstrip().startswith("#") else ""


def _env_name(name: str) -> str:
    return ENV_NAMES.get(name, f"ORB_{name.upper()}")


def _coerce(f, raw: Any) -> Any:
    if raw is None:
        return None
    typ = str(f.type)
    if f.name == "extra_early_closes":
        return {date.fromisoformat(str(k)): time.fromisoformat(str(v)) for k, v in dict(raw).items()}
    if isinstance(raw, str):
        raw = raw.strip()
        if raw == "" and "None" in typ:
            return None
    if typ.startswith("bool"):
        return raw if isinstance(raw, bool) else str(raw).lower() in {"1", "true", "yes", "on"}
    if typ.startswith("int"):
        return int(raw)
    if typ.startswith("float"):
        return float(raw)
    return str(raw) if not isinstance(raw, (dict, list)) else raw


def load_settings(config_path: str | os.PathLike | None = None,
                  env: Mapping[str, str] | None = None, **overrides: Any) -> Settings:
    env = os.environ if env is None else env
    data: dict[str, Any] = {}
    path = config_path or env.get("ORB_CONFIG")
    if path:
        import yaml
        data.update(yaml.safe_load(Path(path).read_text()) or {})
    for f in fields(Settings):
        name = _env_name(f.name)
        if name in env and _clean(env[name]) != "":
            data[f.name] = _clean(env[name])
    data.update({k: v for k, v in overrides.items() if v is not None})
    unknown = set(data) - {f.name for f in fields(Settings)}
    if unknown:
        raise ConfigError(f"Unknown settings: {sorted(unknown)}")
    kwargs = {f.name: _coerce(f, data[f.name]) for f in fields(Settings) if f.name in data}
    settings = Settings(**kwargs)
    validate(settings, env)
    return settings


def validate(s: Settings, env: Mapping[str, str] | None = None) -> None:
    env = os.environ if env is None else env
    if s.mode not in MODES:
        raise ConfigError(f"mode must be one of {MODES}, got {s.mode!r}")
    if s.unexpected_position_action not in ("flatten", "halt"):
        raise ConfigError("unexpected_position_action must be 'flatten' or 'halt'")
    if s.mode == "live":
        env_mode = _clean(env.get("TRADING_MODE", ""))
        env_ok = _clean(env.get("LIVE_TRADING_CONFIRMED", "")).lower() == "true"
        if not (env_mode == "live" and env_ok and s.live_trading_confirmed):
            raise ConfigError("Live trading is locked: set BOTH TRADING_MODE=live and "
                              "LIVE_TRADING_CONFIRMED=true in the environment (owner only).")
    if s.mode == "ib_paper":
        if s.port in LIVE_PORTS:
            raise ConfigError(f"ib_paper mode refuses live gateway port {s.port}")
        if s.ib_account_id and not s.ib_account_id.upper().startswith("D"):
            raise ConfigError(f"IB account {s.ib_account_id!r} is not a paper account "
                              "(paper account ids start with 'D', e.g. DU1234567)")
    for name in ("risk_per_trade", "max_daily_loss_pct", "stop_atr_frac"):
        if not 0 < getattr(s, name) < 1:
            raise ConfigError(f"{name} must be between 0 and 1")
