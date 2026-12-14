"""Risk guard: rules enforced independently of the ORB signal logic.

The guard holds no opinion about entries. The strategy asks it before every order and calls
``check()`` on every bar, on a live timer and on scheduled time alerts; whenever the guard
returns a ``Breach`` the strategy runs its generic ``flatten()`` (cancel every order, close
every position) regardless of what the signal logic thinks.

Rules
* Max daily loss (default 2% of the session's starting equity, realized + unrealized):
  flatten, cancel and halt until the next session.
* Max contracts per order and per position.
* Protective stop must be ACCEPTED within ``stop_ack_timeout_secs`` of an entry fill,
  otherwise flatten.
* Startup reconciliation: an unexpected open position triggers ``flatten`` or ``halt``.
* Kill switch: a ``HALT`` file or ``ORB_HALT=1`` flattens and stops trading.
* Hard time stop: nothing may be open at or after the flatten time.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class Breach:
    rule: str
    detail: str
    halt: bool = True          # stop opening new trades afterwards


class RiskGuard:
    def __init__(self, max_daily_loss_pct: float = 0.02, max_order_qty: int = 10,
                 max_position_qty: int = 10, stop_ack_timeout_secs: float = 5.0,
                 unexpected_position_action: str = "flatten", halt_file: str | os.PathLike = "HALT",
                 env: Mapping[str, str] | None = None) -> None:
        self.max_daily_loss_pct = max_daily_loss_pct
        self.max_order_qty = max_order_qty
        self.max_position_qty = max_position_qty
        self.stop_ack_timeout_ns = int(stop_ack_timeout_secs * 1e9)
        self.unexpected_position_action = unexpected_position_action
        self.halt_file = Path(halt_file)
        self._env = env
        self.session_day: date | None = None
        self.start_equity: float | None = None
        self.halted_reason: str | None = None   # cleared at the next session (except kill switch)
        self.permanent_halt = False             # startup 'halt' action: needs a restart
        self.pending_stop_since_ns: int | None = None

    # ------------------------------------------------------------------ session
    def new_session(self, day: date, equity: float | None) -> None:
        self.session_day = day
        self.start_equity = equity if equity and equity > 0 else None
        if not self.permanent_halt and not self.kill_switch_active():
            self.halted_reason = None

    @property
    def halted(self) -> bool:
        return self.halted_reason is not None or self.permanent_halt

    def halt(self, reason: str) -> None:
        self.halted_reason = reason

    # ------------------------------------------------------------------ rules
    def kill_switch_active(self) -> bool:
        env = os.environ if self._env is None else self._env
        return self.halt_file.exists() or env.get("ORB_HALT", "").strip() == "1"

    def daily_loss_breached(self, equity_now: float | None) -> bool:
        if not self.start_equity or equity_now is None:
            return False
        return equity_now <= self.start_equity * (1 - self.max_daily_loss_pct)

    def allowed_qty(self, qty: int, current_abs_position: float = 0.0) -> int:
        """Clip an order to the per-order and per-position caps (0 = do not trade)."""
        room = self.max_position_qty - int(abs(current_abs_position))
        return max(0, min(int(qty), self.max_order_qty, room))

    def entry_filled(self, ts_ns: int) -> None:
        self.pending_stop_since_ns = ts_ns

    def stop_accepted(self) -> None:
        self.pending_stop_since_ns = None

    def stop_ack_overdue(self, now_ns: int) -> bool:
        return (self.pending_stop_since_ns is not None
                and now_ns - self.pending_stop_since_ns >= self.stop_ack_timeout_ns)

    def startup_action(self, net_position: float) -> str | None:
        if net_position == 0:
            return None
        if self.unexpected_position_action == "halt":
            self.permanent_halt = True
            self.halted_reason = "unexpected position at startup"
        return self.unexpected_position_action

    @staticmethod
    def past_flatten_time(now_ny: time, flatten_at: time, session_open: time) -> bool:
        """True from the flatten time until the next session open (overnight included)."""
        return now_ny >= flatten_at or now_ny < session_open

    def check(self, *, now_ns: int, now_ny: time, flatten_at: time, session_open: time,
              equity_now: float | None, has_exposure: bool) -> Breach | None:
        """Evaluate every rule; return the first breach that requires a flatten."""
        if self.kill_switch_active():
            self.halted_reason = "kill switch"
            if has_exposure:
                return Breach("kill_switch", "HALT file or ORB_HALT=1")
            return None
        if self.stop_ack_overdue(now_ns):
            self.pending_stop_since_ns = None
            return Breach("stop_not_accepted", "protective stop not ACCEPTED in time", halt=False)
        if self.daily_loss_breached(equity_now):
            already = self.halted_reason == "max daily loss"
            self.halted_reason = "max daily loss"
            if has_exposure or not already:
                return Breach("max_daily_loss",
                              f"equity {equity_now:,.2f} <= {(1 - self.max_daily_loss_pct):.0%} "
                              f"of {self.start_equity:,.2f}")
        if has_exposure and self.past_flatten_time(now_ny, flatten_at, session_open):
            return Breach("hard_time_stop", f"exposure at {now_ny} after {flatten_at}", halt=False)
        return None
