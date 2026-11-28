"""株価の取得元。

取得元は PriceSource の形にそろえておき、yfinance が使えなくなったら
J-Quants などに差し替えられるようにする（D-07）。
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Protocol

import pandas as pd

from auto_stock_trade.db import PRICE_COLUMNS


class PriceSource(Protocol):
    def fetch(
        self, tickers: list[str], *, start: date | None = None, years: int | None = None
    ) -> pd.DataFrame:
        """日足を取得する。

        start を指定したらその日以降、years を指定したら過去 N 年分を返す。
        戻り値は縦長の DataFrame（列は db.PRICE_COLUMNS、date は "YYYY-MM-DD"）。
        データが取れなかった銘柄は含めない。
        """
        ...


_YF_COLUMNS = {
    "Open": "open",
    "High": "high",
    "Low": "low",
    "Close": "close",
    "Adj Close": "adj_close",
    "Volume": "volume",
    "Dividends": "dividend",
    "Stock Splits": "split",
}


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=PRICE_COLUMNS)


class YFinanceSource:
    """yfinance（Yahoo Finance の非公式 API）から取得する。"""

    def __init__(self, batch_size: int = 50, pause_sec: float = 1.0, retries: int = 2):
        self.batch_size = batch_size
        self.pause_sec = pause_sec
        self.retries = retries

    def fetch(
        self, tickers: list[str], *, start: date | None = None, years: int | None = None
    ) -> pd.DataFrame:
        if not tickers:
            return _empty()
        if start is None:
            start = date.today() - timedelta(days=365 * (years or 10) + 7)

        frames: list[pd.DataFrame] = []
        for i in range(0, len(tickers), self.batch_size):
            batch = tickers[i : i + self.batch_size]
            frames.append(self._download(batch, start, threads=True))
            if i + self.batch_size < len(tickers):
                time.sleep(self.pause_sec)
        got = set().union(*(set(f["ticker"]) for f in frames))

        # 一時的なエラー（yfinance 内部キャッシュのロックなど）に備えて、1銘柄ずつ取り直す
        for _ in range(self.retries):
            missing = [t for t in tickers if t not in got]
            if not missing:
                break
            for t in missing:
                f = self._download([t], start, threads=False)
                frames.append(f)
                got |= set(f["ticker"])

        frames = [f for f in frames if not f.empty]
        return pd.concat(frames, ignore_index=True) if frames else _empty()

    def _download(self, tickers: list[str], start: date, *, threads: bool) -> pd.DataFrame:
        import yfinance as yf

        raw = yf.download(
            tickers,
            start=start.isoformat(),
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            actions=True,
            progress=False,
            threads=threads,
        )
        if raw is None or raw.empty:
            return _empty()
        out = []
        level0 = set(raw.columns.get_level_values(0))
        for t in tickers:
            if t not in level0:
                continue
            sub = raw[t].rename(columns=_YF_COLUMNS).dropna(subset=["close"])
            if sub.empty:
                continue
            sub = sub.reindex(columns=PRICE_COLUMNS[2:])
            sub["dividend"] = sub["dividend"].fillna(0.0)
            sub["split"] = sub["split"].fillna(0.0)
            sub.insert(0, "date", pd.DatetimeIndex(sub.index).strftime("%Y-%m-%d"))
            sub.insert(0, "ticker", t)
            out.append(sub.reset_index(drop=True))
        return pd.concat(out, ignore_index=True) if out else _empty()
