"""戦略C6 の成績が、銘柄の選び方の偏り（選定バイアス・生存者バイアス）によるものかを確かめる。

    uv run python scripts/fetch_index_members.py
    uv run python scripts/experiments/fetch_research_prices.py
    uv run python scripts/experiments/c6_bias.py

同じ C6 を、次の銘柄群で動かして比べる:
- PayPay: 今の PayPay証券の取扱銘柄（これまでの検証と同じ。後から人気になった銘柄を含む）
- 当時の指数: 各月の初めに S&P500／日経225 に採用されていた銘柄だけ（後知恵なし）
- 今の指数: 今の S&P500／日経225 の採用銘柄を、過去にさかのぼって使う（後知恵あり）
- PayPayかつ当時の指数: PayPay の取扱銘柄のうち、その月に指数に採用されていたもの

合格基準（結果を見る前に決めた。2026-11-30）:
「当時の指数」で、保有5/維持20 が、学習期間と検証期間の両方で、次の3つを満たすこと
 1. 基準 ETF を持ち続けるより年率が高い
 2. 同じ銘柄群の均等保有より年率が高い
 3. 同じ条件で銘柄だけランダムに選んだ 100 回のうち、95% 以上を上回る

コスト（D-27 の前提）: 日本株は SBI（滑り0.1%）、米国株は PayPay（0.7%+為替0.22%）。
約定は日米とも次の営業日の始値。最低注文金額・1株単位の制約・税金・為替変動は考えない。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from datetime import date
from multiprocessing import get_context

import numpy as np
import pandas as pd

from auto_stock_trade import PROJECT_ROOT, db
from auto_stock_trade.backtest import (
    MARKETS,
    benchmark_equity,
    cagr,
    run_backtest,
    summarize,
)
from auto_stock_trade.config import db_path
from auto_stock_trade.index_members import load_members, membership_mask
from auto_stock_trade.indicators import add_indicators
from auto_stock_trade.quality import check_prices
from auto_stock_trade.strategies import MomentumStrategy
from auto_stock_trade.universe import load_universe

COST = {"JP": 0.001, "US": 0.007 + 0.35 / 159.4}
INDEX = {"JP": "N225", "US": "SP500"}
PERIODS = {
    "全期間": (None, None),
    "学習(〜2022)": (None, "2022-12-31"),
    "検証(2023〜)": ("2023-01-01", None),
}
N_RANDOM = 100
REUSED = {"PARA"}  # 採用期間の株価が、同じコードを使い回した別の銘柄のものと疑われる
C6 = MomentumStrategy(name="C6", mom_col="mom126")
VARIANTS = {"保有3/維持10": (C6, 3), "保有5/維持20": (replace(C6, keep_rank=20), 5)}
KEEP = [
    *("ticker", "date", "open", "close", "adj_close", "sma200", "turnover20"),
    *("rows", "raw_factor", "mom63", "mom126", "mom189", "mom252_21"),
]


@dataclass(frozen=True)
class RandomPick(MomentumStrategy):
    """買いの条件は C6 と同じで、順位だけランダム。順位は約半年ごとに引き直す。"""

    seed: int = 0

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        block = df["date"].dt.year * 2 + (df["date"].dt.month > 6)
        codes, uniq = pd.factorize(df["ticker"] + "_" + block.astype(str))
        df["rand"] = np.random.default_rng(self.seed).random(len(uniq))[codes]
        return MomentumStrategy.prepare(replace(self, mom_col="rand"), df)

    def entry_mask(self, df: pd.DataFrame) -> pd.Series:
        return (
            df["rebalance"]
            & (df["mom_rank"] <= self.keep_rank)
            & (df["mom126"] > 0)
            & (df["close"] > df["sma200"])
        )


G: dict = {}  # 子プロセスと共有するデータ（fork で引き継ぐ）


def job(args) -> dict:
    kind, strat, mp, uname, period = args
    start, end = PERIODS[period]
    res = run_backtest(
        G["ind"],
        strat,
        G["cfg"],
        max_positions=mp,
        min_order=0,
        excluded=G["excluded"],
        start=start,
        end=end,
        member=G["masks"][uname],
        stale_days=14,
    )
    s = summarize(res)
    out = {"kind": kind, "u": uname, "period": period, "cagr": s["年率"], "dd": s["最大DD"]}
    out |= {"n": s["取引数"], "win": s.get("勝率", 0.0), "mean": s.get("平均リターン", 0.0)}
    out["days"] = s.get("平均保有日数", 0.0)
    if kind.startswith("C6"):
        t = res.trades.sort_values("pnl", ascending=False)
        total = t["pnl"].sum()
        out["top5"] = t["pnl"].head(5).sum() / total if total > 0 else np.nan
        out["top"] = " ".join(f"{r.ticker}({r.ret:+.0%})" for r in t.head(8).itertuples())
    return out


def equal_weight(mask: pd.Series, period: str) -> pd.Series:
    """銘柄群の均等保有（毎日リバランス、コストなし）。前日に対象だった銘柄の騰落率を平均する。"""
    ind = G["ind"]
    r = ind.groupby("ticker")["adj_close"].pct_change(fill_method=None)
    prev = mask.groupby(ind["ticker"]).shift(1, fill_value=False)
    daily = r[prev].groupby(ind["date"][prev]).mean().fillna(0).clip(-0.2, 0.2)
    start, end = PERIODS[period]
    return (1 + daily.loc[start:end]).cumprod()


def pct(x: float) -> str:
    return f"{x:+.1%}"


def load_market(m: str, uni: pd.DataFrame, mem: pd.DataFrame) -> pd.DataFrame:
    """株価を読み、共有データ G を用意する。"""
    index = INDEX[m]
    paypay = set(uni.loc[uni["market"] == m, "yf_ticker"])
    names = set(mem.loc[mem["index"] == index, "yf_ticker"])
    prices = []
    for path in (db_path(), db_path().parent / "research.db"):
        conn = db.connect(path)
        prices.append(db.load_prices(conn, sorted(paypay | names)))
        conn.close()
    px = pd.concat([p for p in prices if len(p)], ignore_index=True)
    px = px[px["date"] <= "2026-11-27"].reset_index(drop=True)
    # 上場廃止で更新が止まった銘柄は残す（stale は除外の理由にしない）
    issues = check_prices(px, dict.fromkeys(px["ticker"].unique(), m))
    bad = issues[(issues["severity"] == "error") & (issues["check_name"] != "stale")]
    ind = add_indicators(px)
    a = ind.groupby("ticker")["adj_close"]
    ind["mom63"] = ind["adj_close"] / a.shift(63) - 1
    ind["mom189"] = ind["adj_close"] / a.shift(189) - 1
    ind = ind[KEEP].copy()
    pit = membership_mask(ind, mem, index)
    last_month = mem.loc[mem["index"] == index, "last_month"].max()
    now = set(mem[(mem["index"] == index) & (mem["last_month"] == last_month)]["yf_ticker"])
    in_pp = ind["ticker"].isin(paypay)
    G.update(
        ind=ind,
        cfg=replace(MARKETS[m], spread=COST[m], exec_next_open=True),
        excluded=set(bad["ticker"]) | REUSED,
        masks={
            "PayPay": in_pp,
            "当時の指数": pit,
            "今の指数": ind["ticker"].isin(now),
            "PayPayかつ当時の指数": in_pp & pit,
        },
    )
    return ind


def coverage(m: str, ind: pd.DataFrame, mem: pd.DataFrame) -> list[str]:
    """採用銘柄のうち、株価が手に入った割合。"""
    sub = mem[mem["index"] == INDEX[m]]
    have = {t: (g.min(), g.max()) for t, g in ind.groupby("ticker")["date"]}
    rows = []
    for y in range(2017, 2027):
        ym, d = f"{y}-06", pd.Timestamp(f"{y}-06-15")
        s = sub[(sub["first_month"] <= ym) & (sub["last_month"] >= ym)]["yf_ticker"]
        ok = [t in have and have[t][0] <= d <= have[t][1] for t in s]
        row = {"年": y, "採用銘柄": len(s), "株価あり": sum(ok), "割合": f"{np.mean(ok):.1%}"}
        rows.append(row)
    missing = sorted(set(sub["yf_ticker"]) - set(have))
    return [
        "### 株価が手に入った割合（各年6月の採用銘柄）",
        "",
        pd.DataFrame(rows).to_markdown(index=False),
        "",
        f"- 株価がまったく取れなかった銘柄: {len(missing)}（{' '.join(missing)}）",
        f"- 品質チェックで除外した銘柄: {' '.join(sorted(G['excluded'])) or 'なし'}",
        "",
    ]


def make_jobs() -> list[tuple]:
    jobs = []
    for u in G["masks"]:
        for p in PERIODS:
            for v, (st, mp) in VARIANTS.items():
                jobs.append((f"C6 {v}", st, mp, u, p))
    for u in ("PayPay", "当時の指数"):
        for p in PERIODS:
            for i in range(N_RANDOM):
                rp = RandomPick(mom_col="mom126", keep_rank=20, seed=i)
                jobs.append(("random", rp, 5, u, p))
    for col in ("mom63", "mom126", "mom189", "mom252_21"):
        st = replace(C6, mom_col=col, keep_rank=20)
        jobs += [(f"LB {col}", st, 5, "当時の指数", p) for p in PERIODS]
    for d in (0, 3, 6, 9, 12, 15):
        st = replace(C6, keep_rank=20, rebalance_day=d)
        jobs += [(f"DAY {d}", st, 5, "当時の指数", p) for p in PERIODS]
    return jobs


def main() -> int:
    uni = load_universe()
    mem = load_members()
    out: list[str] = []
    verdict: list[str] = []
    for m in ["JP", "US"]:
        ind = load_market(m, uni, mem)
        with get_context("fork").Pool(5) as pool:
            res = pd.DataFrame(pool.map(job, make_jobs(), chunksize=4))
        print(m, "完了", len(res), flush=True)

        out += [f"## {'日本株（日経225）' if m == 'JP' else '米国株（S&P500）'}", ""]
        out += coverage(m, ind, mem)
        ok_all = True
        for p in PERIODS:
            etf = cagr(benchmark_equity(ind, MARKETS[m].benchmark, *PERIODS[p]))
            rows = []
            for u, mask in G["masks"].items():
                ew = cagr(equal_weight(mask, p))
                here = res[(res["u"] == u) & (res["period"] == p)]
                rnd = here[here["kind"] == "random"]
                for v in VARIANTS:
                    r = here[here["kind"] == f"C6 {v}"].iloc[0]
                    main_v = v == "保有5/維持20"
                    beat = (rnd["cagr"] < r["cagr"]).mean() if len(rnd) and main_v else None
                    rows.append(
                        {
                            "銘柄群": u,
                            "設定": v,
                            "年率": pct(r["cagr"]),
                            "最大DD": pct(r["dd"]),
                            "勝率": f"{r['win']:.0%}",
                            "1回平均": pct(r["mean"]),
                            "取引数": r["n"],
                            "均等保有": pct(ew),
                            "ETF": pct(etf),
                            "ランダム中央値": pct(rnd["cagr"].median()) if len(rnd) else "",
                            "ランダムに勝つ割合": "" if beat is None else f"{beat:.0%}",
                        }
                    )
                    if u == "当時の指数" and main_v and p != "全期間":
                        c1, c2, c3 = r["cagr"] > etf, r["cagr"] > ew, beat >= 0.95
                        ok_all = ok_all and c1 and c2 and c3
                        mk = {True: "○", False: "×"}
                        verdict.append(
                            f"| {m} | {p} | {pct(r['cagr'])} | {mk[bool(c1)]}（{pct(etf)}） | "
                            f"{mk[bool(c2)]}（{pct(ew)}） | {mk[bool(c3)]}（{beat:.0%}） |"
                        )
            out += [f"### {p}", "", pd.DataFrame(rows).to_markdown(index=False), ""]
        for title, pre in [
            ("上昇率を測る期間", "LB "),
            ("月初から何営業日後に入れ替えるか", "DAY "),
        ]:
            sub = res[res["kind"].str.startswith(pre)]
            rows = []
            for k, g in sub.groupby("kind", sort=False):
                row = {title: k[len(pre) :]}
                for p in PERIODS:
                    x = g[g["period"] == p].iloc[0]
                    row[f"{p} 年率"], row[f"{p} 最大DD"] = pct(x["cagr"]), pct(x["dd"])
                rows.append(row)
            out += [f"### 当時の指数・保有5/維持20: {title}", ""]
            out += [pd.DataFrame(rows).to_markdown(index=False), ""]
        full = res[res["period"] == "全期間"]
        out += ["### 利益の集中（全期間、保有5/維持20）", ""]
        for u in G["masks"]:
            r = full[(full["kind"] == "C6 保有5/維持20") & (full["u"] == u)].iloc[0]
            out.append(f"- {u}: 上位5取引が利益に占める割合 {r['top5']:.0%}。{r['top']}")
        d1 = full[full["kind"] == "C6 保有5/維持20"]["days"].mean()
        d2 = full[full["kind"] == "random"]["days"].mean()
        out += [
            "",
            f"- 平均保有日数: C6 {d1:.0f}日 / ランダム {d2:.0f}日"
            "（ランダムの方が短ければ、コストの分だけランダムが不利）",
            "",
        ]
        verdict.append(f"| {m} | **判定** | {'**合格**' if ok_all else '**不合格**'} | | | |")

    head = [
        f"# C6 の偏りの検証（{date.today():%Y-%m-%d}）",
        "",
        "- 合格基準は結果を見る前に決めた（`scripts/experiments/c6_bias.py` の冒頭）",
        "- 判定の対象は「当時の指数」の銘柄群・保有5/維持20。○×のカッコ内は比べた相手の年率",
        "- コスト: 日本株 片道0.1%、米国株 片道0.92%。約定は次の営業日の始値",
        "- 上場廃止などで株価が取れない銘柄は検証に入っていない（生存者バイアスが一部残る）",
        "",
        "## 判定",
        "",
        "| 市場 | 期間 | C6 年率 | 1. ETF に勝つ | 2. 均等保有に勝つ | 3. ランダムの95%に勝つ |",
        "|:--|:--|:--|:--|:--|:--|",
        *verdict,
        "",
    ]
    path = PROJECT_ROOT / "docs" / "backtests" / f"{date.today():%Y-%m-%d}_C6-bias.md"
    path.write_text("\n".join(head + out), encoding="utf-8")
    print(f"レポート: {path.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
