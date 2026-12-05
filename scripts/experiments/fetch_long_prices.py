"""検証ループ（experiments/log.md）用に、2013年からの日足を research_long.db に保存する。

    uv run python scripts/experiments/fetch_long_prices.py

対象:
- data/index_members_long.csv にある、2013-06 以降の S&P500・日経225 の採用銘柄
- ベンチマークと指数 ETF（TOPIX: 1348.T・1475.T、日経225: 1321.T、米国: SPY・QQQ・IWM）
- ドル円（JPY=X。米国株の資金3万円をドルに直すのと、PayPay の為替手数料の計算に使う）

本番用の market.db には混ぜない。すでに保存済みの銘柄は取り直さない（途中で止まっても再開できる）。
上場廃止になった銘柄は Yahoo にデータがないことが多い（生存者バイアスが少し残る）。
"""

from __future__ import annotations

import sys
from datetime import date

import pandas as pd

from auto_stock_trade import DATA_DIR, db
from auto_stock_trade.cleaning import clean_prices
from auto_stock_trade.config import db_path
from auto_stock_trade.sources import YFinanceSource

LONG_DB = db_path().parent / "research_long.db"
MEMBERS_LONG = DATA_DIR / "index_members_long.csv"
START = date(2013, 1, 1)
# 1547.T（東証の S&P500 ETF）と SPYM（旧 SPLG。1口が安い S&P500 ETF）は、SPY の戦略を
# 3万円で実際に売買できる形（1株単位）で確かめるため（L10）
EXTRA = ["1348.T", "1475.T", "1321.T", "1547.T", "SPY", "SPYM", "QQQ", "IWM", "JPY=X"]
REUSED = {"PARA"}  # 同じティッカーが別の会社に使い回された銘柄（short_term.py と同じ扱い）


def main() -> int:
    mem = pd.read_csv(MEMBERS_LONG, dtype=str)
    names = sorted((set(mem["yf_ticker"]) - REUSED) | set(EXTRA))
    conn = db.connect(LONG_DB)
    have = set(db.last_dates(conn))
    todo = [t for t in names if t not in have]
    print(
        f"対象 {len(names)} / 保存済み {len(have & set(names))} / 取得する {len(todo)}", flush=True
    )
    src = YFinanceSource(retries=1)
    no_data, cleaned = [], {}
    for i in range(0, len(todo), 100):
        batch = todo[i : i + 100]
        got = src.fetch(batch, start=START)
        for t in batch:
            g = got[got["ticker"] == t]
            if g.empty:
                no_data.append(t)
                continue
            g, notes = clean_prices(g)
            if notes:
                cleaned[t] = notes
            db.replace_prices(conn, t, g)
        conn.commit()
        print(f"  {min(i + 100, len(todo))}/{len(todo)}", flush=True)
    conn.close()
    for t, notes in cleaned.items():
        print(f"データ補正 {t}: " + " / ".join(notes))
    print(f"取得できなかった銘柄 {len(no_data)}:", " ".join(sorted(no_data)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
