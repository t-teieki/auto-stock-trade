import numpy as np
import pandas as pd
import pytest

from auto_stock_trade import db
from auto_stock_trade.quality import check_prices, excluded_tickers, save_issues

DATES = pd.bdate_range("2025-01-01", periods=300)


def series(ticker: str, closes, dates=DATES, volume=1000, split=0.0) -> pd.DataFrame:
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {
            "ticker": ticker,
            "date": dates[: len(closes)],
            "open": closes,
            "high": closes * 1.01,
            "low": closes * 0.99,
            "close": closes,
            "adj_close": closes,
            "volume": volume,
            "dividend": 0.0,
            "split": split,
        }
    )


def base_market(n_tickers: int = 5) -> list[pd.DataFrame]:
    """営業日カレンダーを作るための、問題のない銘柄たち。"""
    rng = np.random.default_rng(0)
    return [
        series(f"{1000 + i}.T", 1000 * np.cumprod(1 + rng.normal(0, 0.01, len(DATES))))
        for i in range(n_tickers)
    ]


def run(*extra: pd.DataFrame) -> pd.DataFrame:
    prices = pd.concat([*base_market(), *extra], ignore_index=True)
    markets = dict.fromkeys(prices["ticker"].unique(), "JP")
    return check_prices(prices, markets)


def checks_of(issues: pd.DataFrame, ticker: str) -> set[tuple[str, str]]:
    sub = issues[issues["ticker"] == ticker]
    return set(zip(sub["check_name"], sub["severity"], strict=True))


def test_clean_market_has_no_issues():
    assert run().empty


def test_short_history():
    issues = run(series("9001.T", [100] * 30, dates=DATES[-30:]))
    assert ("short_history", "error") in checks_of(issues, "9001.T")
    issues = run(series("9002.T", np.linspace(100, 110, 100), dates=DATES[-100:]))
    assert checks_of(issues, "9002.T") == {("short_history", "warn")}


def test_stale():
    issues = run(series("9003.T", np.linspace(100, 110, 280)))  # 最後の20営業日がない
    assert ("stale", "error") in checks_of(issues, "9003.T")


def test_gaps():
    df = series("9004.T", np.linspace(100, 110, 300))
    df = df.drop(index=range(100, 110))  # 10営業日連続で欠け
    assert ("gaps", "warn") in checks_of(run(df), "9004.T")


def test_unadjusted_split_vs_recorded_split():
    closes = np.r_[np.full(150, 1000.0), np.full(150, 500.0)]  # ちょうど半分に
    assert ("suspect_unadjusted_split", "error") in checks_of(
        run(series("9005.T", closes)), "9005.T"
    )

    # 分割の記録があっても、段差が残っていれば調整されていないので error
    df = series("9006.T", closes)
    df.loc[150, "split"] = 2.0
    assert ("suspect_unadjusted_split", "error") in checks_of(run(df), "9006.T")


def test_us_large_move_is_only_warn():
    closes = np.r_[np.full(150, 100.0), np.full(150, 40.0)]  # 実際に起きうる -60%
    prices = pd.concat([series("AAA", closes), *base_market()], ignore_index=True)
    markets = dict.fromkeys(prices["ticker"].unique(), "JP") | {"AAA": "US"}
    found = checks_of(check_prices(prices, markets), "AAA")
    assert found == {("extreme_move", "warn")}


def test_flat_zero_volume_and_illiquid():
    closes = np.linspace(100, 110, 300)
    closes[200:220] = closes[199]
    df = series("9007.T", closes)
    df.loc[200:219, "volume"] = 0
    found = checks_of(run(df), "9007.T")
    assert ("flat_zero_volume", "warn") in found
    assert ("illiquid", "warn") in found


def test_ohlc_inconsistent():
    df = series("9008.T", np.linspace(100, 110, 300))
    df.loc[10, "high"] = df.loc[10, "close"] * 0.9
    assert ("ohlc_inconsistent", "warn") in checks_of(run(df), "9008.T")


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    yield c
    c.close()


def test_save_and_excluded(conn):
    issues = run(series("9001.T", [100] * 30, dates=DATES[-30:]))
    save_issues(conn, issues)
    assert excluded_tickers(conn) == {"9001.T"}
    save_issues(conn, run())  # 入れ替わる
    assert excluded_tickers(conn) == set()
