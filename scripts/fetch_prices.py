"""銘柄マスタの全銘柄の日足を取得して SQLite に保存する。

    uv run python scripts/fetch_prices.py                 # 全銘柄（初回は過去10年分、以降は差分）
    uv run python scripts/fetch_prices.py --market JP     # 日本株だけ
    uv run python scripts/fetch_prices.py --tickers 7203.T AAPL

取得後に全銘柄の品質チェックを行い、結果を data_quality テーブルに保存する。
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
from auto_stock_trade.quality import check_prices, save_issues
from auto_stock_trade.sources import YFinanceSource
from auto_stock_trade.universe import load_universe


def main() -> int:
    parser = argparse.ArgumentParser(description="日足を取得して SQLite に保存する")
    parser.add_argument("--market", choices=["JP", "US", "all"], default="all")
    parser.add_argument("--tickers", nargs="*", help="yfinance のティッカーで絞り込む")
    parser.add_argument("--years", type=int, default=10, help="初回に取得する年数")
    parser.add_argument("--db", type=Path, default=None, help="DB ファイルのパス")
    parser.add_argument("--skip-quality", action="store_true", help="品質チェックを行わない")
    args = parser.parse_args()

    all_uni = load_universe()
    uni = all_uni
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
        issues = None
        if not args.skip_quality:
            # 品質チェックは常に全銘柄で行い、data_quality テーブルを更新する
            markets = dict(zip(all_uni["yf_ticker"], all_uni["market"], strict=True))
            issues = check_prices(db.load_prices(conn, list(markets)), markets)
            save_issues(conn, issues)
    finally:
        conn.close()
    print(report.summary())
    for t, notes in report.cleaned.items():
        print(f"データ補正 {t}: " + " / ".join(notes))
    if report.refetched:
        print("全期間を取り直した銘柄:", " ".join(report.refetched))
    if report.no_data:
        print("取得できなかった銘柄:", " ".join(report.no_data))
    if issues is not None:
        n_err = issues.loc[issues["severity"] == "error", "ticker"].nunique()
        n_warn = issues.loc[issues["severity"] == "warn", "ticker"].nunique()
        print(f"品質チェック: error {n_err} 銘柄（除外）/ warn {n_warn} 銘柄。")
        print("  詳細は scripts/check_quality.py で確認できる")
    print(f"所要時間: {time.monotonic() - started:.0f} 秒")
    return 1 if len(report.no_data) == len(uni) else 0


if __name__ == "__main__":
    sys.exit(main())
