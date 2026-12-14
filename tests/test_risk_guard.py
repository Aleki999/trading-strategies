from datetime import date, time

from orb_bot.risk import RiskGuard

OPEN, FLAT = time(9, 30), time(15, 59)


def check(g, **kw):
    base = dict(now_ns=0, now_ny=time(10, 0), flatten_at=FLAT, session_open=OPEN,
                equity_now=25_000.0, has_exposure=True)
    base.update(kw)
    return g.check(**base)


def test_daily_loss_halts_until_next_session(tmp_path):
    g = RiskGuard(max_daily_loss_pct=0.02, halt_file=tmp_path / "HALT", env={})
    g.new_session(date(2024, 1, 2), 25_000)
    assert check(g, equity_now=24_600) is None
    b = check(g, equity_now=24_500)
    assert b.rule == "max_daily_loss" and b.halt and g.halted
    g.new_session(date(2024, 1, 3), 24_500)
    assert not g.halted


def test_kill_switch_file_and_env(tmp_path):
    f = tmp_path / "HALT"
    g = RiskGuard(halt_file=f, env={})
    assert not g.kill_switch_active()
    f.write_text("")
    assert check(g).rule == "kill_switch" and g.halted
    g.new_session(date(2024, 1, 3), 25_000)
    assert g.halted                                       # stays halted while the file exists
    f.unlink()
    g.new_session(date(2024, 1, 4), 25_000)
    assert not g.halted
    g2 = RiskGuard(halt_file=tmp_path / "nope", env={"ORB_HALT": "1"})
    assert g2.kill_switch_active()


def test_stop_not_accepted_in_time(tmp_path):
    g = RiskGuard(stop_ack_timeout_secs=5, halt_file=tmp_path / "H", env={})
    g.entry_filled(1_000_000_000)
    assert check(g, now_ns=5_000_000_000) is None
    b = check(g, now_ns=6_000_000_000)
    assert b.rule == "stop_not_accepted"
    g.entry_filled(10_000_000_000)
    g.stop_accepted()
    assert check(g, now_ns=60_000_000_000) is None


def test_hard_time_stop(tmp_path):
    g = RiskGuard(halt_file=tmp_path / "H", env={})
    assert check(g, now_ny=time(15, 58)) is None
    assert check(g, now_ny=time(15, 59)).rule == "hard_time_stop"
    assert check(g, now_ny=time(2, 0)).rule == "hard_time_stop"   # overnight
    assert check(g, now_ny=time(16, 30), has_exposure=False) is None


def test_quantity_caps():
    g = RiskGuard(max_order_qty=3, max_position_qty=4, env={})
    assert g.allowed_qty(10) == 3
    assert g.allowed_qty(2) == 2
    assert g.allowed_qty(3, current_abs_position=2) == 2
    assert g.allowed_qty(3, current_abs_position=4) == 0


def test_startup_reconciliation_actions():
    assert RiskGuard(env={}).startup_action(0) is None
    assert RiskGuard(unexpected_position_action="flatten", env={}).startup_action(2) == "flatten"
    g = RiskGuard(unexpected_position_action="halt", env={})
    assert g.startup_action(-1) == "halt" and g.halted
    g.new_session(date(2024, 1, 3), 25_000)
    assert g.halted                                       # needs a restart / manual action
