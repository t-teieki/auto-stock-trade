"""Q12: 戦略C6 の大きな下落を抑える工夫を比べる実験。

    uv run python scripts/experiments/c6_drawdown.py

進め方（過剰最適化を避けるため、試す設定は先に決めておく）:
1. 下の GRID の組み合わせを、学習期間（〜2022年）でバックテストする
2. 学習期間の「カルマー比（年率 ÷ 最大ドローダウンの大きさ）」が高い設定を選ぶ
3. 選んだ設定を、検証期間（2023年〜）で確かめる
4. ETF との組み合わせ（コア・サテライト）と、日本株・米国株の組み合わせも同じように比べる

資金の大きさに左右されないよう、最低注文金額は 0 にして比べる（最後に1万円の場合も出す）。
"""

from __future__ import annotations

import itertools
import sys
from dataclasses import replace
from datetime import date

import pandas as pd

from auto_stock_trade import PROJECT_ROOT, db
from auto_stock_trade.backtest import (
    MARKETS,
    benchmark_equity,
    blend_equity,
    cagr,
    max_drawdown,
    run_backtest,
)
from auto_stock_trade.config import db_path
from auto_stock_trade.indicators import add_indicators
from auto_stock_trade.quality import excluded_tickers
from auto_stock_trade.strategies import MomentumStrategy
from auto_stock_trade.universe import load_universe

TRAIN = (None, "2022-12-31")
TEST = ("2023-01-01", None)
BASE = MomentumStrategy(name="C6", mom_col="mom126")

GRID = {
    "保有/維持順位": [(3, 10), (5, 10), (5, 20)],
    "値動き調整": [False, True],
    "高値から-25%で売る": [None, 0.25],
    "相場の200日線割れで全部売る": [False, True],
}
CORE_WEIGHTS = [0.0, 0.3, 0.5]  # ETF に置く割合


def label(mp, kr, va, ts, rx) -> str:
    parts = [f"保有{mp}/維持{kr}"]
    if va:
        parts.append("値動き調整")
    if ts:
        parts.append(f"高値-{ts:.0%}売り")
    if rx:
        parts.append("相場割れ全売り")
    return " ".join(parts)


def clip(eq: pd.Series, start, end) -> pd.Series:
    if start:
        eq = eq[eq.index >= pd.Timestamp(start)]
    if end:
        eq = eq[eq.index <= pd.Timestamp(end)]
    return eq / eq.iloc[0]


def metrics(eq: pd.Series) -> dict:
    c, dd = cagr(eq), max_drawdown(eq)
    return {"年率": c, "最大DD": dd, "カルマー": c / abs(dd) if dd < 0 else float("nan")}


def pct(x: float) -> str:
    return f"{x:+.1%}"


def main() -> int:
    uni = load_universe()
    conn = db.connect(db_path())
    excluded = excluded_tickers(conn)
    report = [
        f"# C6 の下落対策の比較（{date.today():%Y-%m-%d}）",
        "",
        "- 目的: Q12。C6（過去6か月の上昇率で月1回選び直す）の最大ドローダウンを抑えられるか",
        "- 設定は学習期間（〜2022年）のカルマー比（年率 ÷ |最大DD|）で選び、"
        "検証期間（2023年〜）で確かめる",
        "- 最低注文金額は 0 で比較（資金の大きさに左右されないように）。スプレッドは往復分を計上",
        "- 「全期間」は学習＋検証を通して1回で動かした結果",
        "",
    ]
    best_curves: dict[str, pd.Series] = {}
    bench_curves: dict[str, pd.Series] = {}

    for m in ["JP", "US"]:
        cfg = MARKETS[m]
        tickers = uni.loc[uni["market"] == m, "yf_ticker"].tolist()
        ind = add_indicators(db.load_prices(conn, tickers))

        def run(strat, mp, start=None, end=None, min_order=0.0, ind=ind, cfg=cfg):
            return run_backtest(
                ind,
                strat,
                cfg,
                max_positions=mp,
                min_order=min_order,
                excluded=excluded,
                start=start,
                end=end,
            )

        rows = []
        for (mp, kr), va, ts, rx in itertools.product(*GRID.values()):
            strat = replace(BASE, keep_rank=kr, vol_adjust=va, trail_stop=ts, regime_exit=rx)
            tr = metrics(run(strat, mp, *TRAIN).equity)
            te = metrics(run(strat, mp, *TEST).equity)
            rows.append(
                {
                    "設定": label(mp, kr, va, ts, rx),
                    "strat": strat,
                    "mp": mp,
                    **{f"学習_{k}": v for k, v in tr.items()},
                    **{f"検証_{k}": v for k, v in te.items()},
                }
            )
            print(m, rows[-1]["設定"], f"学習 {pct(tr['年率'])} {pct(tr['最大DD'])}", flush=True)
        df = pd.DataFrame(rows).sort_values("学習_カルマー", ascending=False)
        base_row = df[df["設定"] == "保有3/維持10"].iloc[0]
        best = df.iloc[0]

        # 全期間で、元の C6 と選んだ設定を比べる
        base_full = run(BASE, 3).equity
        best_full = run(best["strat"], best["mp"]).equity
        best_curves[m] = best_full
        bench = benchmark_equity(ind, cfg.benchmark)
        bench_curves[m] = bench
        real_10k = run(best["strat"], best["mp"], min_order=1_000).equity

        show = df.head(8)
        if base_row["設定"] not in set(show["設定"]):
            show = pd.concat([show, base_row.to_frame().T])
        table = pd.DataFrame(
            {
                "設定": show["設定"],
                "学習 年率": show["学習_年率"].map(pct),
                "学習 最大DD": show["学習_最大DD"].map(pct),
                "学習 カルマー": show["学習_カルマー"].map(lambda x: f"{x:.2f}"),
                "検証 年率": show["検証_年率"].map(pct),
                "検証 最大DD": show["検証_最大DD"].map(pct),
                "検証 カルマー": show["検証_カルマー"].map(lambda x: f"{x:.2f}"),
            }
        )
        rank_test = df["検証_カルマー"].rank(ascending=False)[best.name]
        report += [
            f"## {m}（スプレッド片道 {cfg.spread:.1%}）",
            "",
            f"### 学習期間のカルマー比の上位8設定（全{len(df)}設定。元の C6 は「保有3/維持10」）",
            "",
            table.to_markdown(index=False),
            "",
            f"- 学習期間で1位の設定「{best['設定']}」は、"
            f"検証期間では {int(rank_test)} 位/{len(df)}",
            "",
            "### 全期間（2016〜2026）",
            "",
            pd.DataFrame(
                [
                    {
                        "": "元の C6",
                        **{k: pct(v) for k, v in metrics(base_full).items() if k != "カルマー"},
                    },
                    {
                        "": f"選んだ設定（{best['設定']}）",
                        **{k: pct(v) for k, v in metrics(best_full).items() if k != "カルマー"},
                    },
                    {
                        "": "同じ設定・資金1万円・最低注文1,000円",
                        **{k: pct(v) for k, v in metrics(real_10k).items() if k != "カルマー"},
                    },
                    {
                        "": f"{cfg.benchmark} 保有",
                        **{k: pct(v) for k, v in metrics(bench).items() if k != "カルマー"},
                    },
                ]
            ).to_markdown(index=False),
            "",
        ]

        # コア・サテライト（ETF と組み合わせる）
        core_rows = []
        for w in CORE_WEIGHTS:
            for name, curve in [("元の C6", base_full), ("選んだ設定", best_full)]:
                eq = blend_equity({"c": curve, "etf": bench}, {"c": 1 - w, "etf": w}, cfg.spread)
                tr, te, al = (metrics(clip(eq, *p)) for p in (TRAIN, TEST, (None, None)))
                core_rows.append(
                    {
                        "組み合わせ": f"{name} {1 - w:.0%} + {cfg.benchmark} {w:.0%}",
                        "学習 年率": pct(tr["年率"]),
                        "学習 最大DD": pct(tr["最大DD"]),
                        "検証 年率": pct(te["年率"]),
                        "検証 最大DD": pct(te["最大DD"]),
                        "全期間 年率": pct(al["年率"]),
                        "全期間 最大DD": pct(al["最大DD"]),
                    }
                )
        report += [
            "### ETF と組み合わせる（コア・サテライト、毎月比率を戻す）",
            "",
            pd.DataFrame(core_rows).to_markdown(index=False),
            "",
        ]

    # 日本株と米国株を半分ずつ（為替は考えない）
    mix_rows = []
    all_curves = {f"C6_{k}": v for k, v in best_curves.items()} | {
        f"ETF_{k}": v for k, v in bench_curves.items()
    }
    for name, weights in [
        ("選んだ設定 JP50%+US50%", {"C6_JP": 1, "C6_US": 1}),
        ("ETF JP50%+US50%", {"ETF_JP": 1, "ETF_US": 1}),
        ("選んだ設定 JP25%+US25% + ETF JP25%+US25%", dict.fromkeys(all_curves, 1)),
    ]:
        eq = blend_equity({k: all_curves[k] for k in weights}, weights, 0.006)
        tr, te, al = (metrics(clip(eq, *p)) for p in (TRAIN, TEST, (None, None)))
        mix_rows.append(
            {
                "組み合わせ": name,
                "学習 年率": pct(tr["年率"]),
                "学習 最大DD": pct(tr["最大DD"]),
                "検証 年率": pct(te["年率"]),
                "検証 最大DD": pct(te["最大DD"]),
                "全期間 年率": pct(al["年率"]),
                "全期間 最大DD": pct(al["最大DD"]),
            }
        )
    report += [
        "## 日本株と米国株を半分ずつ持つ（為替は考えない）",
        "",
        pd.DataFrame(mix_rows).to_markdown(index=False),
        "",
    ]
    conn.close()

    out = PROJECT_ROOT / "docs" / "backtests" / f"{date.today():%Y-%m-%d}_C6-drawdown.md"
    out.write_text("\n".join(report), encoding="utf-8")
    print("\n".join(report))
    print(f"\nレポート: {out.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
