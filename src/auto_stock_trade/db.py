"""SQLite の接続・スキーマ・株価の読み書き。

シグナル・ポジション・取引記録のテーブルは Phase 3 で追加する。
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from auto_stock_trade.config import db_path

SCHEMA_VERSION = 2

# 株価（日足）の列。OHLC は株式分割を調整済みの値（yfinance の Close など）。
# adj_close は分割と配当の両方を調整した値。dividend / split はその日の配当額・分割比率。
PRICE_COLUMNS = [
    "ticker",
    "date",
    "open",
    "high",
    "low",
    "close",
    "adj_close",
    "volume",
    "dividend",
    "split",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices_daily (
    ticker    TEXT NOT NULL,           -- yfinance のティッカー（例: 7203.T, AAPL）
    date      TEXT NOT NULL,           -- 取引所の現地日付 YYYY-MM-DD
    open      REAL,
    high      REAL,
    low       REAL,
    close     REAL NOT NULL,
    adj_close REAL,
    volume    INTEGER,
    dividend  REAL NOT NULL DEFAULT 0,
    split     REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (ticker, date)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS fetch_status (
    ticker     TEXT PRIMARY KEY,
    market     TEXT NOT NULL,
    last_date  TEXT,                   -- DB にある最新の日付
    updated_at TEXT NOT NULL,          -- 最後に取得を試みた日時（UTC）
    status     TEXT NOT NULL,          -- ok / full_refetch / no_data / error
    message    TEXT
);

CREATE TABLE IF NOT EXISTS data_quality (
    ticker     TEXT NOT NULL,
    market     TEXT NOT NULL,
    check_name TEXT NOT NULL,          -- short_history / stale / gaps / ... （quality.py 参照）
    severity   TEXT NOT NULL,          -- error（戦略から除外）/ warn（注意）
    detail     TEXT,
    checked_at TEXT NOT NULL           -- チェックした日時（UTC）
);
CREATE INDEX IF NOT EXISTS idx_data_quality_ticker ON data_quality (ticker);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    """DB に接続し、なければスキーマを作る。"""
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    return conn


def _rows(df: pd.DataFrame) -> list[tuple]:
    out = df[PRICE_COLUMNS].astype(object).where(df[PRICE_COLUMNS].notna(), None)
    return list(out.itertuples(index=False, name=None))


def upsert_prices(conn: sqlite3.Connection, df: pd.DataFrame) -> int:
    """株価を追加する（同じ ticker・日付があれば上書き）。"""
    if df.empty:
        return 0
    cols = ", ".join(PRICE_COLUMNS)
    marks = ", ".join("?" for _ in PRICE_COLUMNS)
    updates = ", ".join(f"{c}=excluded.{c}" for c in PRICE_COLUMNS[2:])
    conn.executemany(
        f"INSERT INTO prices_daily ({cols}) VALUES ({marks}) "
        f"ON CONFLICT(ticker, date) DO UPDATE SET {updates}",
        _rows(df),
    )
    return len(df)


def replace_prices(conn: sqlite3.Connection, ticker: str, df: pd.DataFrame) -> int:
    """その銘柄の株価をすべて入れ替える（株式分割などで過去の値が変わったとき）。"""
    conn.execute("DELETE FROM prices_daily WHERE ticker = ?", (ticker,))
    return upsert_prices(conn, df)


def last_dates(conn: sqlite3.Connection) -> dict[str, str]:
    """銘柄ごとの、DB にある最新の日付。"""
    return dict(conn.execute("SELECT ticker, MAX(date) FROM prices_daily GROUP BY ticker"))


def load_prices(
    conn: sqlite3.Connection,
    tickers: list[str] | None = None,
    *,
    start: str | None = None,
) -> pd.DataFrame:
    """株価を DataFrame で読み出す（列は PRICE_COLUMNS、date は datetime）。"""
    sql = f"SELECT {', '.join(PRICE_COLUMNS)} FROM prices_daily WHERE 1=1"
    params: list = []
    if tickers is not None:
        sql += f" AND ticker IN ({', '.join('?' for _ in tickers)})"
        params += tickers
    if start is not None:
        sql += " AND date >= ?"
        params.append(start)
    sql += " ORDER BY ticker, date"
    df = pd.read_sql_query(sql, conn, params=params)
    df["date"] = pd.to_datetime(df["date"])
    return df


def record_status(
    conn: sqlite3.Connection,
    ticker: str,
    market: str,
    status: str,
    message: str | None = None,
) -> None:
    last = conn.execute(
        "SELECT MAX(date) FROM prices_daily WHERE ticker = ?", (ticker,)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO fetch_status (ticker, market, last_date, updated_at, status, message) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(ticker) DO UPDATE SET market=excluded.market, last_date=excluded.last_date, "
        "updated_at=excluded.updated_at, status=excluded.status, message=excluded.message",
        (ticker, market, last, datetime.now(UTC).isoformat(timespec="seconds"), status, message),
    )
