"""銘柄マスタの全銘柄の日足を取得して SQLite に保存する。

    uv run python scripts/fetch_prices.py                 # 全銘柄（初回は過去10年分、以降は差分）
    uv run python scripts/fetch_prices.py --market JP     # 日本株だけ
    uv run python scripts/fetch_prices.py --tickers 7203.T AAPL

DB の場所は既定で ~/.local/share/auto-stock-trade/market.db（環境変数 AST_DB_PATH で変更可）。
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from auto_stock_trade import db
from auto_stock_trade.config import db_path
from auto_stock_trade.prices import update_prices
from auto_stock_trade.sources import YFinanceSource
from auto_stock_trade.universe import load_universe


def main() -> int:
    parser = argparse.ArgumentParser(description="日足を取得して SQLite に保存する")
    parser.add_argument("--market", choices=["JP", "US", "all"], default="all")
    parser.add_argument("--tickers", nargs="*", help="yfinance のティッカーで絞り込む")
    parser.add_argument("--years", type=int, default=10, help="初回に取得する年数")
    parser.add_argument("--db", type=Path, default=None, help="DB ファイルのパス")
    args = parser.parse_args()

    uni = load_universe()
    if args.market != "all":
        uni = uni[uni["market"] == args.market]
    if args.tickers:
        uni = uni[uni["yf_ticker"].isin(args.tickers)]
    if uni.empty:
        print("対象の銘柄がない")
        return 1

    path = args.db or db_path()
    print(f"DB: {path}")
    print(f"対象: {len(uni)} 銘柄")
    started = time.monotonic()
    conn = db.connect(path)
    try:
        report = update_prices(conn, uni, YFinanceSource(), years=args.years)
    finally:
        conn.close()
    print(report.summary())
    if report.refetched:
        print("全期間を取り直した銘柄:", " ".join(report.refetched))
    if report.no_data:
        print("取得できなかった銘柄:", " ".join(report.no_data))
    print(f"所要時間: {time.monotonic() - started:.0f} 秒")
    return 1 if len(report.no_data) == len(uni) else 0


if __name__ == "__main__":
    sys.exit(main())
