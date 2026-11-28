"""PayPay証券の取扱銘柄一覧から data/universe.csv を作り直す。

PayPay証券の公式サイトにある銘柄一覧ページ（/stock/list/ と /us-stock/list/）は、
次の JSON を読み込んで表を描画している。このスクリプトはその JSON を取得し、
このツールで使う銘柄マスタ（CSV）に変換する。

    python scripts/update_universe.py            # 取得して CSV を更新する
    python scripts/update_universe.py --dry-run  # 差分を表示するだけ

標準ライブラリだけで動く。月1回程度、または新規取扱いのお知らせが出たときに実行する。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import urllib.request
from datetime import date
from pathlib import Path

BASE_URL = "https://www.paypay-sec.co.jp"
SOURCES = [
    # (market, asset_type, path)
    ("JP", "stock", "/stock/list/data-stock.json"),
    ("JP", "etf", "/stock/list/data-etf.json"),
    ("JP", "reit", "/stock/list/data-reit.json"),
    ("US", "stock", "/us-stock/list/data-us_stock.json"),
    ("US", "etf", "/us-stock/list/data-us_etf.json"),
]

# レバレッジ型・インバース型（逆連動）ETF の判定に使う語句。
# 値動きが日々複利でずれるため、スイングトレードの対象からは外す（enabled=0）。
LEVERAGED_KEYWORDS = ("倍", "ブル", "ベア", "インバース", "レバレッジ", "逆連動", "チャレンジ")

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "data" / "universe.csv"
FIELDS = [
    "market",  # JP / US
    "asset_type",  # stock / etf / reit
    "code",  # PayPay証券での表示コード（例: 7203, 285A, AAPL）
    "yf_ticker",  # yfinance のティッカー（例: 7203.T, AAPL）
    "name",
    "nisa",  # 成長投資枠の対象なら 1
    "leveraged",  # レバレッジ型・インバース型なら 1
    "enabled",  # スイングトレードの対象にするなら 1（手で 0 に変えてもよい）
    "course",  # ETF のコース名（PayPay証券アプリ上の呼び名）
    "updated",  # この CSV を作った日
]


def fetch_json(path: str) -> list[dict]:
    req = urllib.request.Request(BASE_URL + path, headers={"User-Agent": "auto-stock-trade/0.1"})
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.load(res)


# PayPay証券の表示コードと yfinance のティッカーが一致しないもの。
# scripts/check_tickers.py で取得できなかった銘柄を調べて追加する。
YF_TICKER_OVERRIDES = {
    ("US", "BRKB"): "BRK-B",  # バークシャー・ハサウェイ B株
}


def to_yf_ticker(market: str, code: str) -> str:
    if (market, code) in YF_TICKER_OVERRIDES:
        return YF_TICKER_OVERRIDES[(market, code)]
    if market == "JP":
        return f"{code}.T"
    # yfinance はクラス株の区切りに "-" を使う（例: BRK.B → BRK-B）
    return code.replace(".", "-")


def is_leveraged(asset_type: str, name: str, course: str) -> bool:
    if asset_type != "etf":
        return False
    text = name + course
    return any(k in text for k in LEVERAGED_KEYWORDS)


def build_rows() -> list[dict]:
    today = date.today().isoformat()
    rows: list[dict] = []
    for market, asset_type, path in SOURCES:
        items = fetch_json(path)
        count = 0
        for item in items:
            code = str(item.get("codenumber", "")).strip()
            if not code:  # 50音・アルファベットの見出し行
                continue
            if item.get("app_trade") != "on":  # PayPay証券アプリで取引できないもの
                continue
            name = str(item.get("brand", "")).strip()
            course = str(item.get("course", "")).strip()
            leveraged = is_leveraged(asset_type, name, course)
            rows.append(
                {
                    "market": market,
                    "asset_type": asset_type,
                    "code": code,
                    "yf_ticker": to_yf_ticker(market, code),
                    "name": name,
                    "nisa": int(item.get("nisa_seichou") == "on"),
                    "leveraged": int(leveraged),
                    "enabled": int(not leveraged),
                    "course": course,
                    "updated": today,
                }
            )
            count += 1
        if count == 0:
            raise RuntimeError(f"{path} から銘柄を1件も取得できなかった（形式が変わった可能性）")
    rows.sort(key=lambda r: (r["market"], r["asset_type"], r["code"]))
    return rows


def load_existing() -> dict[tuple[str, str], dict]:
    if not OUTPUT.exists():
        return {}
    with OUTPUT.open(encoding="utf-8", newline="") as f:
        return {(r["market"], r["code"]): r for r in csv.DictReader(f)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="CSV を書き換えずに差分だけ表示する")
    args = parser.parse_args()

    rows = build_rows()
    old = load_existing()

    # 手で enabled=0 にした銘柄はその設定を引き継ぐ
    for r in rows:
        prev = old.get((r["market"], r["code"]))
        if prev is not None and prev.get("enabled") == "0":
            r["enabled"] = 0

    new_keys = {(r["market"], r["code"]) for r in rows}
    added = [r for r in rows if (r["market"], r["code"]) not in old]
    removed = [r for k, r in old.items() if k not in new_keys]

    summary: dict[str, int] = {}
    for r in rows:
        key = f"{r['market']}/{r['asset_type']}"
        summary[key] = summary.get(key, 0) + 1
    print("銘柄数:", ", ".join(f"{k}={v}" for k, v in summary.items()), f"(合計 {len(rows)})")
    print(
        "スイング対象外（レバレッジ型・インバース型など）:",
        sum(1 for r in rows if not r["enabled"]),
    )
    if old:
        print(f"追加: {len(added)} 件")
        for r in added:
            print(f"  + {r['market']} {r['code']} {r['name']}")
        print(f"取扱終了: {len(removed)} 件")
        for r in removed:
            print(f"  - {r['market']} {r['code']} {r['name']}")

    if args.dry_run:
        return 0

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"書き出し: {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
