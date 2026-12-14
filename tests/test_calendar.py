from datetime import date, time

from orb_bot import calendar as cal


def test_holidays_are_not_trading_days():
    for d in [date(2024, 7, 4), date(2024, 3, 29), date(2023, 6, 19), date(2024, 11, 28),
              date(2024, 12, 25), date(2024, 1, 15), date(2025, 1, 9), date(2022, 12, 26)]:
        assert not cal.is_trading_day(d), d
    assert cal.is_trading_day(date(2024, 7, 5))
    assert not cal.is_trading_day(date(2024, 7, 6))          # Saturday
    assert cal.is_trading_day(date(2021, 12, 31))           # NYSE open: Sat New Year not observed


def test_early_closes_and_flatten_15_min_before():
    d = date(2024, 11, 29)                                  # day after Thanksgiving
    assert cal.session_close(d) == time(13, 15)
    assert cal.flatten_time(d) == time(13, 0)
    assert cal.flatten_time(date(2024, 12, 24)) == time(13, 0)
    assert cal.flatten_time(date(2024, 7, 3)) == time(13, 0)
    assert cal.flatten_time(date(2024, 12, 23)) == time(15, 59)
    extra = {date(2024, 12, 23): time(12, 0)}
    assert cal.flatten_time(date(2024, 12, 23), extra_early_closes=extra) == time(11, 45)


def test_expiry_and_roll():
    assert cal.expiry(2026, 12) == date(2026, 12, 18)
    assert cal.roll_date(2026, 12) == date(2026, 12, 10)    # CME roll: Thursday, 8 days before
    assert cal.front_symbol(date(2026, 12, 9)) == "MESZ6"
    assert cal.front_symbol(date(2026, 12, 10)) == "MESH7"
    assert cal.front_symbol(date(2026, 12, 14)) == "MESH7"
    assert cal.front_symbol(date(2027, 1, 20)) == "MESH7"
    assert cal.front_symbol(date(2026, 12, 9), roll_days_before=10) == "MESH7"
    assert cal.front_symbol(date(2026, 9, 1)) == "MESU6"
