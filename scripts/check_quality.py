"""DB の株価データの品質をチェックし、結果を data_quality テーブルに保存する。

    uv run python scripts/check_quality.py           # 要約と error の一覧を表示
    uv run python scripts/check_quality.py --all     # warn も含めて全件表示

severity=error の銘柄は、シグナル判定とバックテストから除外する。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from auto_stock_trade import db
from auto_stock_trade.config import db_path
from auto_stock_trade.quality import check_prices, save_issues
from auto_stock_trade.universe import load_universe


def main() -> int:
    parser = argparse.ArgumentParser(description="株価データの品質チェック")
    parser.add_argument("--all", action="store_true", help="warn も含めて全件表示する")
    parser.add_argument("--db", type=Path, default=None, help="DB ファイルのパス")
    args = parser.parse_args()

    uni = load_universe()
    markets = dict(zip(uni["yf_ticker"], uni["market"], strict=True))
    names = dict(zip(uni["yf_ticker"], uni["name"], strict=True))

    conn = db.connect(args.db or db_path())
    try:
        prices = db.load_prices(conn, list(markets))
        issues = check_prices(prices, markets)
        save_issues(conn, issues)
    finally:
        conn.close()

    checked = prices["ticker"].nunique()
    no_data = sorted(set(markets) - set(prices["ticker"]))
    err = issues[issues["severity"] == "error"]
    print(f"チェックした銘柄: {checked}（DB にデータがない銘柄: {len(no_data)}）")
    print(f"error のある銘柄: {err['ticker'].nunique()}（シグナル判定・バックテストから除外）")
    print(f"warn のある銘柄: {issues[issues['severity'] == 'warn']['ticker'].nunique()}")
    if not issues.empty:
        summary = issues.groupby(["severity", "check_name"])["ticker"].nunique()
        print("\nチェック項目ごとの銘柄数:")
        print(summary.to_string())

    show = issues if args.all else err
    if not show.empty:
        print("\n" + ("全件:" if args.all else "error の一覧:"))
        with pd.option_context("display.max_rows", None, "display.width", 200):
            out = show.assign(name=show["ticker"].map(names))
            cols = ["ticker", "name", "check_name", "severity", "detail"]
            print(out[cols].to_string(index=False))
    if no_data:
        print("\nDB にデータがない銘柄:", " ".join(no_data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
