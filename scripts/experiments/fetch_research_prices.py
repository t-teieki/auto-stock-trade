"""過去の指数採用銘柄のうち、銘柄マスタにないものの日足を research.db に保存する。

    uv run python scripts/experiments/fetch_research_prices.py

本番用の market.db には混ぜない。上場廃止になった銘柄は Yahoo にデータがないことが多い。
"""

from __future__ import annotations

import sys

import pandas as pd

from auto_stock_trade import db
from auto_stock_trade.config import db_path
from auto_stock_trade.index_members import load_members
from auto_stock_trade.prices import update_prices
from auto_stock_trade.sources import YFinanceSource

RESEARCH_DB = db_path().parent / "research.db"


def main() -> int:
    main_conn = db.connect(db_path())
    have = set(db.last_dates(main_conn))
    main_conn.close()
    mem = load_members()[["index", "yf_ticker"]].drop_duplicates()
    mem["market"] = mem["index"].map({"SP500": "US", "N225": "JP"})
    uni = pd.DataFrame(mem[~mem["yf_ticker"].isin(have)])
    print(f"採用歴のある銘柄 {len(mem)} / 新しく取得する銘柄 {len(uni)}", flush=True)
    conn = db.connect(RESEARCH_DB)
    report = update_prices(conn, uni, YFinanceSource(retries=1), years=10)
    conn.close()
    print(report.summary())
    for t, notes in report.cleaned.items():
        print(f"データ補正 {t}: " + " / ".join(notes))
    print("取得できなかった銘柄:", " ".join(sorted(report.no_data)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
