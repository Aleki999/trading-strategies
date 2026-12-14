import pandas as pd

from orb_bot.data import dbn_to_frame


class FakeStore:
    def to_df(self, **_):
        idx = pd.DatetimeIndex(["2024-01-02 14:30", "2024-01-02 14:31"], tz="UTC", name="ts_event")
        return pd.DataFrame({"rtype": 33, "publisher_id": 1, "instrument_id": 1, "open": [1.0, 2.0],
                             "high": [2.0, 3.0], "low": [0.5, 1.5], "close": [1.5, 2.5],
                             "volume": [10, 20], "symbol": "MES.v.0"}, index=idx)


def test_databento_open_stamp_becomes_close_stamp():
    df = dbn_to_frame(FakeStore())
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert df.index[0] == pd.Timestamp("2024-01-02 14:31", tz="UTC")   # 09:30 bar closes 09:31 ET
