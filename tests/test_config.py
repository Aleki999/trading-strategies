import pytest

from orb_bot.config import ConfigError, load_settings


def test_defaults_are_paper():
    s = load_settings(env={})
    assert s.mode == "ib_paper" and s.port == 4002 and not s.is_live


def test_env_parsing_with_inline_comments():
    s = load_settings(env={"TRADING_MODE": "sandbox   # comment", "ORB_MAX_ORDER_QTY": "3",
                           "ORB_RISK_PER_TRADE": "0.005"})
    assert s.mode == "sandbox" and s.max_order_qty == 3 and s.risk_per_trade == 0.005


def test_live_is_locked_without_both_flags():
    with pytest.raises(ConfigError):
        load_settings(env={"TRADING_MODE": "live"})
    with pytest.raises(ConfigError):
        load_settings(env={"TRADING_MODE": "live", "LIVE_TRADING_CONFIRMED": "false"})
    with pytest.raises(ConfigError):                       # CLI --mode live without env flags
        load_settings(env={"LIVE_TRADING_CONFIRMED": "true"}, mode="live")


def test_live_unlocks_only_with_both_flags():
    s = load_settings(env={"TRADING_MODE": "live", "LIVE_TRADING_CONFIRMED": "true"})
    assert s.is_live and s.port == 4001


def test_paper_refuses_live_port_and_live_account():
    with pytest.raises(ConfigError):
        load_settings(env={"IB_PORT": "4001"})
    with pytest.raises(ConfigError):
        load_settings(env={"IB_ACCOUNT_ID": "U1234567"})
    assert load_settings(env={"IB_ACCOUNT_ID": "DU1234567", "IB_PORT": "4004"}).port == 4004


def test_yaml_file(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("mode: sandbox\nmax_daily_loss_pct: 0.03\nextra_early_closes:\n  '2026-12-24': '12:00'\n")
    s = load_settings(p, env={})
    assert s.mode == "sandbox" and s.max_daily_loss_pct == 0.03
    assert list(s.extra_early_closes.values())[0].hour == 12
