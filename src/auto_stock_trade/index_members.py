"""過去の時点の指数採用銘柄（S&P500・日経225）。

「今買える銘柄」だけで過去を検証すると、後から人気になった銘柄が混じる（選定バイアス）。
それを避けるため、各月の初めに採用されていた銘柄を、Wikipedia の過去の版から復元する。
data/index_members.csv に「いつからいつまで採用されていたか」の形で保存する。
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from auto_stock_trade import DATA_DIR

MEMBERS_CSV = DATA_DIR / "index_members.csv"

# 指数 → (Wikipedia のページ名, 採用銘柄数として正しいと見なす範囲)
INDEXES = {
    "SP500": ("List of S&P 500 companies", (495, 512)),
    "N225": ("Nikkei 225", (218, 228)),
}

# 指数から外れた後に社名が変わった会社（Wikipedia の採用銘柄の表からは分からないもの）
LATER_RENAMES = {"GPS": "GAP", "FBHS": "FBIN", "HFC": "DINO", "ADS": "BFH"}

_US_ROW = re.compile(r"\{\{\s*(?:Nyse|Nasdaq|BZX|Cboe)\w*\s*\|\s*([A-Za-z.\-]+)", re.I)
_JP_CODE = re.compile(r"\{\{\s*tyo2?\s*\|\s*(\d\w{3})\s*\}\}", re.I)


def parse_sp500(wikitext: str) -> dict[str, str]:
    """採用銘柄の表から {ティッカー: CIK（米国の企業番号）} を取り出す。"""
    start = wikitext.find("{|")
    table = wikitext[start : wikitext.find("\n|}", start)]
    out = {}
    for row in table.split("\n|-"):
        m = _US_ROW.search(row)
        if not m:
            continue
        cik = re.search(r"\b0\d{9}\b", row)
        out[m.group(1).upper().replace(".", "-")] = cik.group(0) if cik else ""
    return out


def parse_n225(wikitext: str) -> dict[str, str]:
    m = re.search(r"\n==\s*Components\s*==", "\n" + wikitext)
    if not m:
        return {}
    body = wikitext[m.end() - 1 :]
    end = re.search(r"\n==[^=]", body)
    body = body[: end.start()] if end else body
    return {f"{c.upper()}.T": "" for c in _JP_CODE.findall(body)}


def rename_steps(monthly: dict[str, dict[str, str]]) -> list[tuple[str, str, str, str]]:
    """社名変更などでティッカーが変わった記録 (月, CIK, 古い, 新しい) を時系列で返す。

    あるティッカーが消えた月に、同じ CIK の別のティッカーが新しく現れたら、変更とみなす。
    """
    months = sorted(monthly)
    steps = []
    for prev, cur in zip(months, months[1:], strict=False):
        new = {c: s for s, c in monthly[cur].items() if s not in monthly[prev] and c}
        for s, c in monthly[prev].items():
            if c and s not in monthly[cur] and c in new:
                steps.append((cur, c, s, new[c]))
    return steps


def latest_ticker(ticker: str, cik: str, month: str, steps: list) -> str:
    """その月のティッカーを、今のティッカーに直す。

    同じコードが別会社に使い回されることがあるので、CIK が同じで、その月より後の変更だけをたどる。
    """
    for m, c, old, new in steps:
        if m > month and c == cik and old == ticker:
            ticker = new
    return LATER_RENAMES.get(ticker, ticker)


def to_intervals(index: str, monthly: dict[str, dict[str, str]]) -> pd.DataFrame:
    """月ごとの採用銘柄を、連続した採用期間（最初の月〜最後の月）にまとめる。"""
    months = sorted(monthly)
    steps = rename_steps(monthly)
    sets = {m: {latest_ticker(s, c, m, steps) for s, c in monthly[m].items()} for m in months}
    rows = []
    for name in sorted(set().union(*sets.values())):
        first = None
        for m, nxt in zip(months, [*months[1:], None], strict=True):
            if name not in sets[m]:
                continue
            first = first or m
            if nxt is None or name not in sets[nxt]:
                rows.append((index, name, first, m))
                first = None
    return pd.DataFrame(rows, columns=["index", "yf_ticker", "first_month", "last_month"])


def load_members(path: Path = MEMBERS_CSV) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str)


def membership_mask(df: pd.DataFrame, members: pd.DataFrame, index: str) -> pd.Series:
    """株価の各行（ticker, date）が、その月に指数に採用されていれば True。"""
    month = df["date"].dt.year * 12 + df["date"].dt.month
    mask = pd.Series(False, index=df.index)
    groups = df.groupby("ticker").groups
    for r in members[members["index"] == index].itertuples():
        if r.yf_ticker not in groups:
            continue
        idx = groups[r.yf_ticker]
        lo, hi = (int(x[:4]) * 12 + int(x[5:7]) for x in (r.first_month, r.last_month))
        mask.loc[idx] = mask.loc[idx] | month.loc[idx].between(lo, hi)
    return mask
