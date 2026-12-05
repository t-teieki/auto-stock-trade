"""S&P500・日経225 の過去の採用銘柄を、Wikipedia の過去の版から復元して保存する。

    uv run python scripts/fetch_index_members.py
    uv run python scripts/fetch_index_members.py --first-month 2013-06 \
        --out data/index_members_long.csv

2つ目は、学習期間を2015年から始める検証（docs/research.md の 9.2）のために、さかのぼって復元する。

各月について「その月の1日より前の最後の版」を読む（その時点で知ることができた情報だけを使う）。
Wikipedia に負担をかけないよう、版の一覧を先に読み、必要な版の本文だけをまとめて取得する。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd

from auto_stock_trade.config import db_path
from auto_stock_trade.index_members import (
    INDEXES,
    MEMBERS_CSV,
    parse_n225,
    parse_sp500,
    rename_steps,
    to_intervals,
)

FIRST_MONTH = "2016-11"
PAUSE_SEC = 5.0
BATCH = 10
PARSERS = {"SP500": parse_sp500, "N225": parse_n225}


def api(**params) -> dict:
    q = {"action": "query", "format": "json", "formatversion": 2} | params
    url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": "python-research-script/1.0"})
    for attempt in range(6):
        time.sleep(PAUSE_SEC)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError) as e:  # 混雑時は間をあけて取り直す
            wait = 30.0 * (attempt + 1)
            if isinstance(e, urllib.error.HTTPError):
                after = e.headers.get("Retry-After") or ""
                wait = max(wait, float(after) if after.isdigit() else 0.0)
            print(f"  再試行 {attempt + 1}（{wait:.0f}秒待つ）: {e}", flush=True)
            time.sleep(wait)
    raise RuntimeError("Wikipedia から取得できない")


def list_revisions(title: str, end: str) -> list[tuple[str, int]]:
    """(日時, 版の番号) の一覧（古い順）。本文は読まない。"""
    out: list[tuple[str, int]] = []
    cont: dict = {}
    while True:
        d = api(
            prop="revisions",
            titles=title,
            rvlimit=500,
            rvprop="ids|timestamp",
            rvend=end,
            **cont,
        )
        revs = d["query"]["pages"][0].get("revisions", [])
        out += [(r["timestamp"], r["revid"]) for r in revs]
        if "continue" not in d:
            return sorted(out)
        cont = d["continue"]


def fetch_texts(ids: list[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    for i in range(0, len(ids), BATCH):
        todo = ids[i : i + BATCH]
        while todo:  # 大きすぎて途中で切れたら、残りを取り直す
            d = api(
                prop="revisions",
                revids="|".join(map(str, todo)),
                rvprop="ids|content",
                rvslots="main",
            )
            got = {
                r["revid"]: r["slots"]["main"].get("content", "")
                for p in d["query"].get("pages", [])
                for r in p.get("revisions", [])
            }
            if not got:
                break
            out |= got
            todo = [x for x in todo if x not in got]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--first-month", default=FIRST_MONTH, help="復元を始める月（YYYY-MM）")
    ap.add_argument("--out", default=str(MEMBERS_CSV), help="保存先の CSV")
    args = ap.parse_args()
    first = pd.Period(args.first_month, freq="M")
    rvend = f"{first - 6}-01T00:00:00Z"  # 最初の月より半年前までの版を読む
    frames = []
    # 読み終えた版は保存しておき、途中で止まっても取り直さない
    cache_path = db_path().parent / "index_members_revs.json"
    cache: dict[str, dict] = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    months = pd.period_range(first, pd.Timestamp.today().to_period("M"), freq="M")
    for index, (title, (lo, hi)) in INDEXES.items():
        revs = list_revisions(title, rvend)
        print(f"{index}: 版 {len(revs)} 件", flush=True)
        chosen: dict[str, tuple[str, dict]] = {}
        back = dict.fromkeys(map(str, months), 1)  # 何個前の版を見るか
        pending = [str(m) for m in months]
        for _ in range(8):  # 件数がおかしい版（荒らし・編集途中）は、1つ前の版を見る
            want = {}
            for m in pending:
                before = [r for r in revs if r[0] < f"{m}-01T00:00:00Z"]
                if len(before) >= back[m]:
                    want[m] = before[-back[m]]
            need = sorted({rid for _, rid in want.values() if str(rid) not in cache})
            for rid, text in fetch_texts(need).items():
                cache[str(rid)] = PARSERS[index](text)
            cache_path.write_text(json.dumps(cache))
            rest = []
            for m in pending:
                if m not in want:
                    continue
                ts, rid = want[m]
                got = cache.get(str(rid), {})
                if lo <= len(got) <= hi:
                    chosen[m] = (ts, got)
                else:
                    print(f"  {index} {m}: 版 {ts[:10]} は {len(got)} 銘柄", flush=True)
                    back[m] += 1
                    rest.append(m)
            pending = rest
            if not pending:
                break
        monthly: dict[str, dict[str, str]] = {}
        for m in map(str, months):
            if m in chosen:
                monthly[m] = chosen[m][1]
            elif not monthly:  # 最初の月から読めない場合は、読める月から始める
                print(f"{index} {m}: 読める版がない。この月は使わない", flush=True)
            else:
                prev = str(pd.Period(m, freq="M") - 1)
                print(f"{index} {m}: 読める版がない。前月の一覧を使う", flush=True)
                monthly[m] = monthly[prev]
        lag = [
            (pd.Timestamp(f"{m}-01", tz="UTC") - pd.Timestamp(ts)).days
            for m, (ts, _) in chosen.items()
        ]
        print(f"{index}: 版の古さ 中央値 {pd.Series(lag).median():.0f}日 最大 {max(lag)}日")
        print(f"{index} ティッカー変更: {len(rename_steps(monthly))} 件")
        frames.append(to_intervals(index, monthly))
    out = pd.concat(frames, ignore_index=True)
    out.to_csv(args.out, index=False, lineterminator="\n")
    print(out.groupby("index")["yf_ticker"].nunique())
    return 0


if __name__ == "__main__":
    sys.exit(main())
