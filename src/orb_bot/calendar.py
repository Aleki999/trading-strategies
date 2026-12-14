"""Session calendar and MES contract rolls. All times are America/New_York.

* US equity-market holidays (no RTH session: the bot does not trade).
* Early closes: CME equity index futures halt at 12:15 CT = 13:15 ET on the NYSE half days
  (July 3, the day after Thanksgiving, Christmas Eve). Extra dates (e.g. a 12:00 ET close)
  can be passed through config as ``extra_early_closes``.
* MES quarterly contracts (H, M, U, Z) expire on the third Friday of the contract month.
  CME's standard roll date is the Thursday eight days before expiry (the second Thursday of
  the month); the bot switches to the next contract on that day, or ``roll_days_before``
  calendar days before expiry if configured.
"""
from __future__ import annotations

from datetime import date, time, timedelta
from functools import lru_cache

NY = "America/New_York"
MONTH_CODES = {3: "H", 6: "M", 9: "U", 12: "Z"}
CME_EARLY_CLOSE = time(13, 15)

# One-off market closures (national days of mourning etc.).
SPECIAL_CLOSURES = {date(2018, 12, 5), date(2025, 1, 9)}


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(year: int) -> date:  # Anonymous Gregorian algorithm
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=None)
def holidays(year: int) -> frozenset[date]:
    out = {
        _nth_weekday(year, 1, 0, 3),       # MLK day
        _nth_weekday(year, 2, 0, 3),       # Presidents' day
        _easter(year) - timedelta(days=2),  # Good Friday
        _last_weekday(year, 5, 0),         # Memorial day
        _observed(date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1),       # Labor day
        _nth_weekday(year, 11, 3, 4),      # Thanksgiving
        _observed(date(year, 12, 25)),
    }
    ny = date(year, 1, 1)
    if ny.weekday() != 5:                  # NYSE does not observe a Saturday New Year on Dec 31
        out.add(_observed(ny))
    if year >= 2022:
        out.add(_observed(date(year, 6, 19)))  # Juneteenth
    out |= {d for d in SPECIAL_CLOSURES if d.year == year}
    return frozenset(out)


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in holidays(d.year)


@lru_cache(maxsize=None)
def early_closes(year: int) -> frozenset[date]:
    out = set()
    jul3 = date(year, 7, 3)
    if jul3.weekday() < 4:                 # Mon-Thu (a Friday July 3 is the observed holiday)
        out.add(jul3)
    out.add(_nth_weekday(year, 11, 3, 4) + timedelta(days=1))  # day after Thanksgiving
    xmas_eve = date(year, 12, 24)
    if xmas_eve.weekday() < 5:
        out.add(xmas_eve)
    return frozenset(d for d in out if is_trading_day(d))


def session_close(d: date, regular: time = time(16, 0),
                  extra_early_closes: dict[date, time] | None = None) -> time:
    """Close of the RTH session on day ``d`` (ET)."""
    if extra_early_closes and d in extra_early_closes:
        return extra_early_closes[d]
    if d in early_closes(d.year):
        return CME_EARLY_CLOSE
    return regular


def flatten_time(d: date, regular_flatten: time = time(15, 59), regular_close: time = time(16, 0),
                 minutes_before_early_close: int = 15,
                 extra_early_closes: dict[date, time] | None = None) -> time:
    """15:59 on a normal day; 15 minutes before an early close."""
    close = session_close(d, regular_close, extra_early_closes)
    if close == regular_close:
        return regular_flatten
    h, m = divmod(close.hour * 60 + close.minute - minutes_before_early_close, 60)
    return time(h, m)


# ---------------------------------------------------------------------- MES contracts
def expiry(year: int, month: int) -> date:
    """Third Friday of the contract month."""
    return _nth_weekday(year, month, 4, 3)


def roll_date(year: int, month: int, roll_days_before: int | None = None) -> date:
    """Day on which we stop trading this contract and switch to the next one."""
    exp = expiry(year, month)
    return exp - timedelta(days=8 if roll_days_before is None else roll_days_before)


def front_contract(d: date, roll_days_before: int | None = None) -> tuple[int, int]:
    """(year, month) of the contract to trade on day ``d``."""
    y, m = d.year, d.month
    m = ((m - 1) // 3 + 1) * 3                # next quarterly month (or this one)
    for _ in range(3):
        if d < roll_date(y, m, roll_days_before):
            return y, m
        m += 3
        if m > 12:
            y, m = y + 1, m - 12
    raise AssertionError("unreachable")


def contract_symbol(year: int, month: int, root: str = "MES") -> str:
    """IB / Databento raw symbol, e.g. MESZ6 (single-digit year)."""
    return f"{root}{MONTH_CODES[month]}{year % 10}"


def front_symbol(d: date, root: str = "MES", roll_days_before: int | None = None) -> str:
    return contract_symbol(*front_contract(d, roll_days_before), root=root)
