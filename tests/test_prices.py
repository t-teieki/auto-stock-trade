from datetime import UTC, date, datetime

import pandas as pd
import pytest

from auto_stock_trade import db
from auto_stock_trade.prices import last_complete_date, update_prices


class FakeSource:
    """テスト用の取得元。銘柄ごとの全期間データを持ち、start/years に応じて返す。"""

    def __init__(self, data: dict[str, pd.DataFrame]):
        self.data = data
        self.calls: list[tuple[tuple[str, ...], date | None, int | None]] = []

    def fetch(self, tickers, *, start=None, years=None):
        self.calls.append((tuple(tickers), start, years))
        frames = []
        for t in tickers:
            df = self.data.get(t)
            if df is None:
                continue
            if start is not None:
                df = df[df["date"] >= start.isoformat()]
            frames.append(df)
        if not frames:
            return pd.DataFrame(columns=db.PRICE_COLUMNS)
        return pd.concat(frames, ignore_index=True)


def make_prices(ticker: str, dates: list[str], closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ticker": ticker,
            "date": dates,
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "adj_close": closes,
            "volume": 1000,
            "dividend": 0.0,
            "split": 0.0,
        }
    )


def universe(*rows: tuple[str, str]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["market", "yf_ticker"])


# 日本時間 2026-11-27(金) 17:00 = 日足が確定した後
AFTER_JP_CLOSE = datetime(2026, 11, 27, 8, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    yield c
    c.close()


def test_last_complete_date():
    # 日本時間 11/27 14:00（取引中）→ 前日、17:00 → 当日
    assert last_complete_date("JP", datetime(2026, 11, 27, 5, 0, tzinfo=UTC)) == date(2026, 11, 26)
    assert last_complete_date("JP", AFTER_JP_CLOSE) == date(2026, 11, 27)
    # ニューヨーク 11/27 03:00（取引前）→ 前日
    assert last_complete_date("US", AFTER_JP_CLOSE) == date(2026, 11, 26)


def test_initial_then_incremental(conn):
    days = ["2026-11-24", "2026-11-25", "2026-11-26"]
    src = FakeSource({"7203.T": make_prices("7203.T", days, [100, 101, 102])})
    uni = universe(("JP", "7203.T"))

    r1 = update_prices(conn, uni, src, now=AFTER_JP_CLOSE)
    assert r1.initial == ["7203.T"]
    assert db.last_dates(conn) == {"7203.T": "2026-11-26"}

    # 翌日分が増えた
    src.data["7203.T"] = make_prices("7203.T", [*days, "2026-11-27"], [100, 101, 102, 103])
    r2 = update_prices(conn, uni, src, now=AFTER_JP_CLOSE)
    assert r2.updated == ["7203.T"]
    assert r2.added_rows == 1
    assert db.last_dates(conn) == {"7203.T": "2026-11-27"}
    # 差分更新では years ではなく start で取得している
    assert src.calls[-1][1] is not None


def test_split_triggers_full_refetch(conn):
    days = ["2026-11-24", "2026-11-25", "2026-11-26"]
    src = FakeSource({"AAPL": make_prices("AAPL", days, [400, 404, 408])})
    uni = universe(("US", "AAPL"))
    now = datetime(2026, 11, 27, 23, 0, tzinfo=UTC)  # ニューヨーク 11/27 18:00
    update_prices(conn, uni, src, now=now)

    # 4分割で過去の値がすべて 1/4 に調整された
    src.data["AAPL"] = make_prices("AAPL", [*days, "2026-11-27"], [100, 101, 102, 103])
    r = update_prices(conn, uni, src, now=now)
    assert r.refetched == ["AAPL"]
    stored = db.load_prices(conn, ["AAPL"])
    assert stored["close"].tolist() == [100, 101, 102, 103]


def test_incomplete_bar_is_excluded(conn):
    src = FakeSource({"7203.T": make_prices("7203.T", ["2026-11-26", "2026-11-27"], [100, 101])})
    during_session = datetime(2026, 11, 27, 3, 0, tzinfo=UTC)  # 日本時間 12:00
    update_prices(conn, universe(("JP", "7203.T")), src, now=during_session)
    assert db.last_dates(conn) == {"7203.T": "2026-11-26"}


def test_no_data_is_reported_and_existing_data_kept(conn):
    src = FakeSource({"7203.T": make_prices("7203.T", ["2026-11-26"], [100])})
    uni = universe(("JP", "7203.T"), ("JP", "9999.T"))
    r = update_prices(conn, uni, src, now=AFTER_JP_CLOSE)
    assert r.no_data == ["9999.T"]

    src.data = {}
    r2 = update_prices(conn, uni, src, now=AFTER_JP_CLOSE)
    assert "7203.T" in r2.no_data
    assert db.last_dates(conn) == {"7203.T": "2026-11-26"}
    status = dict(conn.execute("SELECT ticker, status FROM fetch_status"))
    assert status == {"7203.T": "no_data", "9999.T": "no_data"}


def test_update_repairs_misaligned_split(conn):
    df = make_prices("8227.T", ["2026-11-24", "2026-11-25", "2026-11-26"], [900, 300, 301])
    df.loc[2, "split"] = 3.0
    r = update_prices(
        conn, universe(("JP", "8227.T")), FakeSource({"8227.T": df}), now=AFTER_JP_CLOSE
    )
    assert list(r.cleaned) == ["8227.T"]
    assert db.load_prices(conn, ["8227.T"])["close"].tolist() == [300, 300, 301]
