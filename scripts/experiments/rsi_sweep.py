"""RSI を短期・中期、逆張り・順張りで広く試す（D-33）。

    uv run python scripts/experiments/rsi_sweep.py

試す設定（教科書的な値だけ。結果を見てから足さない）:
- 逆張り: RSI(2)<5・10、RSI(5)<20・30、RSI(14)<30・40 で買う
          × 200日線より上だけ／条件なし
          × 出口（RSI>50 か最長5日／RSI>70 か最長20日／20日後／60日後／120日後）
- 順張り: RSI(14)・RSI(28) が 50・60・70 を上抜けたら買う
          × 出口（RSI<45 か最長120日／20日後／60日後）
最長保有が20日以下を「短期」、60日以上を「中期」と呼ぶ。

合格基準（結果を見る前に決めた。2026-11-30）。市場 × 短期・中期ごとに:
 1. 学習期間の t 値（コスト後の1回平均）が最良の設定を1つ選ぶ（取引30回以上のもの）
 2. その設定が検証期間で、コスト後の平均がプラス・t 値2以上・税引後の運用年率がプラス
    → レベル1 合格
 3. さらに、検証期間の税引後の運用年率が基準の ETF の保有を上回る → レベル2 合格
選んだ1つだけで判定するので、たくさん試したことによる偶然の当たりを避けられる。
参考として、全設定のうち何割が「同じ期間ただ持っていた場合」を上回ったかも見る。

学習・検証の区切りは、個別株が2023年、指数 ETF が2016年。検証期間は D-32 でも使っているので、
完全に新しいデータではない。コストは日本株・ETF が片道0.1%、米国個別株が片道0.92%（D-29）。
t 値は、短期は月単位、中期は取引が重なるので半年単位でまとめて計算する。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date
from multiprocessing import get_context
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import short_term as st

from auto_stock_trade import PROJECT_ROOT

T_VALID = 2.0
MIN_TRADES = 30


@dataclass(frozen=True)
class Setting:
    kind: str  # 逆張り / 順張り
    n: int
    level: float
    trend: bool
    exit_level: float | None
    max_days: int

    @property
    def horizon(self) -> str:
        return "短期" if self.max_days <= 20 else "中期"

    @property
    def label(self) -> str:
        sign = "<" if self.kind == "逆張り" else "↑"
        buy = f"RSI({self.n}){sign}{self.level:g}" + (" 200日線上" if self.trend else "")
        if self.exit_level is None:
            return f"{self.kind} {buy} → {self.max_days}日後"
        out = ">" if self.kind == "逆張り" else "<"
        return f"{self.kind} {buy} → RSI{out}{self.exit_level:g}か{self.max_days}日"


def settings() -> list[Setting]:
    out = []
    for n, lv in [(2, 5), (2, 10), (5, 20), (5, 30), (14, 30), (14, 40)]:
        for trend in (True, False):
            for ex, d in [(50, 5), (70, 20), (None, 20), (None, 60), (None, 120)]:
                out.append(Setting("逆張り", n, lv, trend, ex, d))
    for n in (14, 28):
        for lv in (50, 60, 70):
            for ex, d in [(45, 120), (None, 20), (None, 60)]:
                out.append(Setting("順張り", n, lv, False, ex, d))
    return out


def rsi(c: pd.DataFrame, n: int) -> pd.DataFrame:
    diff = c.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-diff).clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return (100 - 100 / (1 + up / dn)).where(dn > 0, 100.0).where(up.notna())


def signals(s: Setting, d: dict, ok: pd.DataFrame, ma200: pd.DataFrame):
    """(買いの合図, 売りの合図, 優先順位)。どれもその日の終値までの情報だけを使う。"""
    r = rsi(d["C"], s.n)
    if s.kind == "逆張り":
        buy, prio = ok & (r < s.level), r
        sell = r > s.exit_level if s.exit_level is not None else r * 0 > 1
    else:
        buy, prio = ok & (r > s.level) & (r.shift(1) <= s.level), -r
        sell = r < s.exit_level if s.exit_level is not None else r * 0 > 1
    if s.trend:
        buy &= ma200 < d["C"]
    return buy, sell, prio


G: dict = {}


def job(s: Setting) -> dict:
    d, idx, split, cost = G["d"], G["idx"], G["split"], G["cost"]
    buy, sell, prio = signals(s, d, G["ok"], G["ma200"])
    tr = st.hold_trades(d, buy, sell, s.max_days, prio)
    out = {"市場": G["name"], "設定": s.label, "区分": s.horizon, "種類": s.kind}
    if len(tr) < 5:
        return out | {"学_n": 0, "検_n": 0}
    dates = idx[tr["et"].to_numpy()]
    m = dates.year * 12 + dates.month - 1
    group = (m if s.horizon == "短期" else m // 6).to_numpy()
    g = (tr["exit"] / tr["entry"] - 1).to_numpy()
    net = st.net(tr, cost).to_numpy()
    old = np.asarray(dates < split)
    if G["path"] is not None:
        ex = st.excess(tr, *G["path"])
    else:  # 1本だけのとき: 同じ日数を持った場合の、その期間の平均的な値上がりとの差
        lr = np.log(d["C"].iloc[:, 0]).diff()
        days = (tr["xt"] - tr["et"]).to_numpy()
        drift = np.where(old, lr[idx < split].mean(), lr[idx >= split].mean())
        ex = g - np.expm1(drift * days)
    out["平均日数"] = float((tr["xt"] - tr["et"]).mean())
    eq, _ = st.portfolio(tr, d["C"].to_numpy(), cost, G["slots"])
    eq = pd.Series(eq, idx)
    first = idx[int(tr["et"].min())]
    for p, sel, lo, hi in [("学", old, first, split), ("検", ~old, split, None)]:
        n = int(sel.sum())
        out[f"{p}_n"] = n
        if n < 10:
            continue
        e = eq.loc[lo:hi]
        out |= {
            f"{p}_勝率": float((net[sel] > 0).mean()),
            f"{p}_平均": float(net[sel].mean()),
            f"{p}_t": st.cluster_t(net[sel], group[sel]),
            f"{p}_差": float(ex[sel].mean()),
            f"{p}_差t": st.cluster_t(ex[sel], group[sel]),
            f"{p}_年率": st.after_tax(e),
            f"{p}_DD": st.maxdd(e),
            f"{p}_ETF": st.hold_after_tax(G["bench"].loc[lo:hi].dropna()),
            f"{p}_ETFDD": st.maxdd(G["bench"].loc[lo:hi].dropna()),
            f"{p}_粗平均": float(g[sel].mean()),
        }
    return out


def prepare_stocks(m: str) -> None:
    d, mem, bench = st.load_stocks(m)
    G.update(name="日本株" if m == "JP" else "米国株", d=d, ok=mem, bench=bench)
    G.update(idx=d["C"].index, split=st.SPLIT, cost=st.COST[m], slots=st.SLOTS)
    G.update(ma200=d["C"].rolling(200, min_periods=200).mean(), path=st.market_path(d, mem))


def prepare_index(px: pd.DataFrame, t: str) -> None:
    d = st.to_wide(px[px["ticker"] == t])
    ma200 = d["C"].rolling(200, min_periods=200).mean()
    G.update(name=t, d=d, ok=ma200.notna(), ma200=ma200, bench=d["C"].iloc[:, 0], path=None)
    G.update(idx=d["C"].index, split=pd.Timestamp("2016-01-01"), cost=0.001, slots=1)


def judge(res: pd.DataFrame) -> pd.DataFrame:
    """市場×区分ごとに、学習期間で最良の設定を選び、検証期間で判定する。"""
    rows = []
    for (mk, hz), g in res.groupby(["市場", "区分"], sort=False):
        c = g[(g["学_n"] >= MIN_TRADES)].dropna(subset=["学_t"])
        if c.empty:
            continue
        b = c.loc[c["学_t"].idxmax()]
        lv1 = b["検_平均"] > 0 and b["検_t"] >= T_VALID and b["検_年率"] > 0
        lv2 = lv1 and b["検_年率"] > b["検_ETF"]
        rows.append(
            {
                "市場": mk,
                "区分": hz,
                "学習で最良の設定": b["設定"],
                "平均日数": f"{b['平均日数']:.0f}",
                "学習 平均(t)": f"{st.pct(b['学_平均'], 2)} ({b['学_t']:.1f})",
                "検証 回数": b["検_n"],
                "検証 勝率": f"{b['検_勝率']:.0%}",
                "検証 平均(t)": f"{st.pct(b['検_平均'], 2)} ({b['検_t']:.1f})",
                "検証 ただ持つのとの差(t)": f"{st.pct(b['検_差'], 2)} ({b['検_差t']:.1f})",
                "検証 税引後年率": st.pct(b["検_年率"]),
                "検証 最大DD": st.pct(b["検_DD"]),
                "ETF保有 年率/DD": f"{st.pct(b['検_ETF'])} / {st.pct(b['検_ETFDD'])}",
                "レベル1": "○" if lv1 else "×",
                "レベル2": "○" if lv2 else "×",
            }
        )
    return pd.DataFrame(rows)


def overview(res: pd.DataFrame) -> pd.DataFrame:
    """全設定の傾向（選び方に左右されない見方）。"""
    rows = []
    for (mk, hz, kind), g in res.groupby(["市場", "区分", "種類"], sort=False):
        g = g[(g["学_n"] >= MIN_TRADES) & (g["検_n"] >= 10)]
        if g.empty:
            continue
        both = lambda a, b: f"{(a & b).mean():.0%}"  # noqa: E731
        rows.append(
            {
                "市場": mk,
                "区分": hz,
                "種類": kind,
                "設定数": len(g),
                "コスト後プラス（両期間）": both(g["学_平均"] > 0, g["検_平均"] > 0),
                "ただ持つのを上回る（両期間、コスト前）": both(g["学_差"] > 0, g["検_差"] > 0),
                "その差が両期間とも t≥2": both(g["学_差t"] >= 2, g["検_差t"] >= 2),
                "運用で ETF に勝つ（両期間）": both(
                    g["学_年率"] > g["学_ETF"], g["検_年率"] > g["検_ETF"]
                ),
                "差の中央値 学習": st.pct(g["学_差"].median(), 2),
                "差の中央値 検証": st.pct(g["検_差"].median(), 2),
            }
        )
    return pd.DataFrame(rows)


def standouts(res: pd.DataFrame) -> pd.DataFrame:
    """運用で、学習・検証とも ETF 保有に勝った設定（参考。後から選んだもの）。"""
    g = res[(res["学_n"] >= MIN_TRADES) & (res["検_n"] >= 10)]
    g = g[(g["学_年率"] > g["学_ETF"]) & (g["検_年率"] > g["検_ETF"])]
    rows = []
    for r in g.to_dict("records"):
        rows.append(
            {
                "市場": r["市場"],
                "設定": r["設定"],
                "平均日数": f"{r['平均日数']:.0f}",
                "回数 学/検": f"{r['学_n']} / {r['検_n']}",
                "平均(t) 学習": f"{st.pct(r['学_平均'], 2)} ({r['学_t']:.1f})",
                "平均(t) 検証": f"{st.pct(r['検_平均'], 2)} ({r['検_t']:.1f})",
                "差(t) 学習": f"{st.pct(r['学_差'], 2)} ({r['学_差t']:.1f})",
                "差(t) 検証": f"{st.pct(r['検_差'], 2)} ({r['検_差t']:.1f})",
                "年率 学/検": f"{st.pct(r['学_年率'])} / {st.pct(r['検_年率'])}",
                "ETF 学/検": f"{st.pct(r['学_ETF'])} / {st.pct(r['検_ETF'])}",
                "最大DD 学/検": f"{st.pct(r['学_DD'])} / {st.pct(r['検_DD'])}",
            }
        )
    return pd.DataFrame(rows)


# -------------------------------------------------- 合格した設定の点検（結果を見た後）

BASE = Setting("逆張り", 14, 30, False, None, 120)


def robust_job(args) -> dict:
    """米国株 RSI(14)<30 → 120日後 を、条件を1つずつ変えて運用する。"""
    kind, val = args
    d, ok = G["d"], G["ok"]
    s, slots = BASE, st.SLOTS
    if kind == "保有日数":
        s = Setting("逆張り", 14, 30, False, None, val)
    elif kind == "RSIの基準":
        s = Setting("逆張り", 14, val, False, None, 120)
    elif kind == "RSIの日数":
        s = Setting("逆張り", val, 30, False, None, 120)
    elif kind == "銘柄数":
        slots = val
    buy, sell, prio = signals(s, d, ok, G["ma200"])
    rng = np.random.default_rng(val if isinstance(val, int) else 0)
    if kind == "合図の中でランダム":
        prio = pd.DataFrame(rng.random(prio.shape), prio.index, prio.columns)
    elif kind == "同じ日にランダムな銘柄":
        n = buy.sum(axis=1).to_numpy()
        z = np.where(ok.to_numpy(), rng.random(ok.shape), np.inf)
        k = np.argsort(np.argsort(z, axis=1), axis=1)
        buy = pd.DataFrame((k < n[:, None]) & ok.to_numpy(), buy.index, buy.columns)
        prio = pd.DataFrame(rng.random(prio.shape), prio.index, prio.columns)
    tr = st.hold_trades(d, buy, sell, s.max_days, prio)
    out = {"kind": kind, "val": val}
    for p, lo, hi in [("学", None, G["split"]), ("検", G["split"], None)]:
        dt = G["idx"][tr["et"].to_numpy()]
        sel = np.asarray(dt < G["split"]) if p == "学" else np.asarray(dt >= G["split"])
        sub = tr[sel]
        if kind == "開始をずらす":  # その期間の最初の val 営業日は何も買わない
            t0 = 0 if p == "学" else int(np.argmax(G["idx"] >= G["split"]))
            first = max(t0, int(sub["et"].min()))
            sub = sub[sub["et"] >= first + val]
        eq, taken = st.portfolio(sub, d["C"].to_numpy(), G["cost"], slots)
        e = pd.Series(eq, G["idx"]).loc[lo:hi]
        e = e.loc[G["idx"][int(sub["et"].min())] :]
        out[p] = st.after_tax(e)
        out[p + "n"] = len(taken)
    return out


def robust() -> list[str]:
    prepare_stocks("US")
    jobs = [("元の設定", 0)]
    jobs += [("銘柄数", v) for v in (3, 10, 20, 40)]
    jobs += [("保有日数", v) for v in (80, 100, 140, 160)]
    jobs += [("RSIの基準", v) for v in (25, 35)]
    jobs += [("RSIの日数", v) for v in (10, 21)]
    jobs += [("開始をずらす", v) for v in range(10, 121, 10)]
    jobs += [("合図の中でランダム", v) for v in range(100)]
    jobs += [("同じ日にランダムな銘柄", v) for v in range(100)]
    with get_context("fork").Pool(5) as pool:
        r = pd.DataFrame(pool.map(robust_job, jobs, chunksize=2))
    base = r.iloc[0]
    b = G["bench"].dropna()
    etf = {
        "学": st.hold_after_tax(b.loc[: G["split"]]),
        "検": st.hold_after_tax(b.loc[G["split"] :]),
    }
    rows = []
    for x in r[~r["kind"].str.contains("ランダム|ずらす")].itertuples():
        rows.append(
            {
                "変えたもの": x.kind,
                "値": x.val or "",
                "税引後年率 学習": st.pct(x.学),
                "税引後年率 検証": st.pct(x.検),
                "取引数 学/検": f"{x.学n} / {x.検n}",
            }
        )
    out = ["## 点検: 唯一レベル2に合格した設定（米国株 RSI(14)<30 → 120日後）", ""]
    out += [f"- SPY 保有（税引後）: 学習 {st.pct(etf['学'])}、検証 {st.pct(etf['検'])}"]
    out += ["- 上の判定では学習期間から運用を続け、ここでは期間の初めに現金から始める。"]
    out += ["  同じ設定でも検証の年率が変わるのは、どの日に枠が空くかに左右されるため", ""]
    out += [pd.DataFrame(rows).to_markdown(index=False), ""]
    rows = []
    for k in ("開始をずらす", "合図の中でランダム", "同じ日にランダムな銘柄"):
        g = r[r["kind"] == k]
        for p, lab in (("学", "学習"), ("検", "検証")):
            q = g[p].quantile([0.05, 0.5, 0.95]).map(st.pct)
            rows.append(
                {
                    "条件": k,
                    "期間": lab,
                    "試行": len(g),
                    "下位5%": q.iloc[0],
                    "中央値": q.iloc[1],
                    "上位5%": q.iloc[2],
                    "SPY に勝った割合": f"{(g[p] > etf[p]).mean():.0%}",
                    "元の設定が上回った割合": f"{(g[p] < base[p]).mean():.0%}",
                }
            )
    return out + [pd.DataFrame(rows).to_markdown(index=False), ""]


def main() -> int:
    todo = settings()
    res = []
    for m in ("JP", "US"):
        prepare_stocks(m)
        with get_context("fork").Pool(5) as pool:
            res += pool.map(job, todo, chunksize=1)
        print(m, "完了", flush=True)
    px = st.load_index_prices()
    for t in st.INDEX_TICKERS:
        prepare_index(px, t)
        with get_context("fork").Pool(5) as pool:
            res += pool.map(job, todo, chunksize=2)
        print(t, "完了", flush=True)
    res = pd.DataFrame(res)
    res.to_csv(st.db_path().parent / "rsi_sweep.csv", index=False)
    jd, so = judge(res), standouts(res)
    n1, n2 = (jd["レベル1"] == "○").sum(), (jd["レベル2"] == "○").sum()
    md = [
        f"# RSI の使い方の網羅検証（{date.today():%Y-%m-%d}）",
        "",
        "- 合格基準は結果を見る前に決めた（`scripts/experiments/rsi_sweep.py` の冒頭）",
        f"- 設定 {len(todo)} 通り × 対象 {res['市場'].nunique()}（個別株と ETF）。`^N225` は参考",
        "- 「ただ持つのとの差」は、同じ期間に市場平均（1本のときはその ETF）を持った場合との差",
        "  （コスト前）。0前後なら、RSI の合図に銘柄やタイミングを選ぶ力がないことを示す",
        "",
        "## 判定（学習期間で最良の設定を、検証期間で試す）",
        "",
        f"- レベル1 合格: {n1} / {len(jd)}、レベル2（ETF 保有に勝つ）合格: {n2} / {len(jd)}",
        "",
        jd.to_markdown(index=False),
        "",
        "## 全設定の傾向",
        "",
        overview(res).to_markdown(index=False),
        "",
        "## 参考: 運用で学習・検証とも ETF 保有に勝った設定（後から選んだもの）",
        "",
        so.to_markdown(index=False) if len(so) else "なし",
        "",
        *robust(),
    ]
    p = PROJECT_ROOT / "docs" / "backtests" / f"{date.today():%Y-%m-%d}_rsi-sweep.md"
    p.write_text("\n".join(md), encoding="utf-8")
    print(f"レポート: {p.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
