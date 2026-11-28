"""銘柄マスタの全ティッカーが yfinance で取得できるかを確認する。

    uv run python scripts/check_tickers.py

直近1か月の日足を取得し、データが取れなかった銘柄を一覧表示する。
"""

from __future__ import annotations

import sys

import pandas as pd
import yfinance as yf

from auto_stock_trade.universe import load_universe

BATCH_SIZE = 100


def main() -> int:
    uni = load_universe()
    tickers = uni["yf_ticker"].tolist()
    print(f"確認対象: {len(tickers)} 銘柄")

    rows_by_ticker: dict[str, int] = {}
    last_date: dict[str, pd.Timestamp] = {}
    for i in range(0, len(tickers), BATCH_SIZE):
        batch = tickers[i : i + BATCH_SIZE]
        df = yf.download(
            batch,
            period="1mo",
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            progress=False,
            threads=True,
        )
        for t in batch:
            if t not in df.columns.get_level_values(0):
                rows_by_ticker[t] = 0
                continue
            close = df[t]["Close"].dropna()
            rows_by_ticker[t] = len(close)
            if len(close):
                last_date[t] = close.index.max()

    # 一時的なエラー（yfinance 内部キャッシュのロックなど）に備えて、1銘柄ずつ取り直す
    for t in [t for t, n in rows_by_ticker.items() if n == 0]:
        close = yf.download(
            t, period="1mo", interval="1d", auto_adjust=False, progress=False, threads=False
        )["Close"].dropna()
        rows_by_ticker[t] = len(close)
        if len(close):
            last_date[t] = close.index.max()

    missing = [t for t, n in rows_by_ticker.items() if n == 0]
    print(f"取得できた: {len(tickers) - len(missing)} / 取得できなかった: {len(missing)}")
    if missing:
        info = uni.set_index("yf_ticker").loc[missing, ["market", "asset_type", "name"]]
        print(info.to_string())

    by_market = uni.assign(rows=uni["yf_ticker"].map(rows_by_ticker)).groupby("market")["rows"]
    print("市場ごとの取得日数（中央値）:", by_market.median().to_dict())
    if last_date:
        latest = pd.Series(last_date)
        print("最新日付:", latest.max().date(), "/ 最も古い最新日付:", latest.min().date())
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
