"""PayPay証券と SBI証券で、同じ戦略の成績（勝率・期待値・年率など）を比べる実験。

    uv run python scripts/experiments/broker_compare.py

比べ方:
1. 手数料だけの差: 端株可・最低注文金額なしにそろえ、まったく同じ売買にコストだけ変えて当てる
   （売買の判定は資金量に左右されないので、取引の一覧は全シナリオで一致する）
2. 1株単位の制約: SBI証券は日米とも1株単位なので、資金額ごとに成績がどう変わるかを見る
3. 約定のタイミング: 日本株は翌営業日の始値。米国株も次の始値にそろえる
   （これまでの PayPay の「その日の終値で約定」は、別のシナリオとして残す）

為替の変動・税金・配当は考えない。銘柄は PayPay証券の取扱銘柄（SBI証券でも買えると仮定）。
"""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd

from auto_stock_trade import PROJECT_ROOT, db
from auto_stock_trade.backtest import (
    MARKETS,
    benchmark_equity,
    cagr,
    max_drawdown,
    run_backtest,
    summarize,
    universe_equal_weight,
)
from auto_stock_trade.config import db_path
from auto_stock_trade.indicators import add_indicators
from auto_stock_trade.quality import excluded_tickers
from auto_stock_trade.strategies import STRATEGIES, MomentumStrategy
from auto_stock_trade.universe import load_universe

USDJPY = 159.4  # 2026-11-30。1株の値段を円に直すためだけに使う（過去も一定とみなす）
PAYPAY_FX = 0.35 / USDJPY  # PayPay証券の米国株の為替手数料（1ドルあたり35銭、片道）
SLIP = 0.001  # 滑り（狙った価格と実際の約定価格のずれ）の想定。片道

# (名前, 片道コスト, 翌営業日の始値で約定するか)
SCENARIOS = {
    "JP": [
        ("コスト0（参考）", 0.0, True),
        ("SBI（S株 手数料0）+滑り0.1%", SLIP, True),
        ("PayPay 0.5%", 0.005, True),
    ],
    "US": [
        ("コスト0（参考）", 0.0, True),
        ("SBI NISA（手数料0）+滑り0.1%", SLIP, True),
        ("SBI 特定 0.495%+滑り0.1%", 0.00495 + SLIP, True),
        ("PayPay 0.7%+為替0.22%", 0.007 + PAYPAY_FX, True),
        ("（前回の前提）PayPay 0.7%・終値約定", 0.007, False),
    ],
}
# 1株単位の検証で使う SBI のコスト
SBI = {"JP": ("SBI", SLIP), "US": ("SBI 特定", 0.00495 + SLIP)}
CAPITALS = [10_000, 50_000, 100_000, 300_000, 1_000_000]
PERIODS = {
    "全期間": (None, None),
    "学習(〜2022)": (None, "2022-12-31"),
    "検証(2023〜)": ("2023-01-01", None),
}
C6 = MomentumStrategy(name="C_モメンタム6か月", mom_col="mom126")
TARGETS = [
    ("A 押し目買い", STRATEGIES["A"], 3),
    ("B ブレイクアウト", STRATEGIES["B"], 3),
    ("C6 保有3/維持10", C6, 3),
    ("C6 保有5/維持20", replace(C6, keep_rank=20), 5),
]


def mean_ci(trades: pd.DataFrame, n: int = 2000) -> tuple[float, float]:
    """1取引の平均リターンの95%信頼区間。同じ月に始めた取引は連動しやすいので月単位で引き直す。"""
    g = trades.groupby(pd.to_datetime(trades["entry_date"]).dt.to_period("M"))["ret"]
    sums, counts = g.sum().to_numpy(), g.count().to_numpy()
    idx = np.random.default_rng(0).integers(0, len(sums), (n, len(sums)))
    means = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    return float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))


def p(x: float, d: int = 1) -> str:
    return f"{x:+.{d}%}"


def main() -> int:
    uni = load_universe()
    conn = db.connect(db_path())
    excluded = excluded_tickers(conn)
    out: list[str] = []
    for m in ["JP", "US"]:
        ind = add_indicators(
            db.load_prices(conn, uni.loc[uni["market"] == m, "yf_ticker"].tolist())
        )
        fx = USDJPY if m == "US" else 1.0
        out += [f"## {'日本株' if m == 'JP' else '米国株'}", ""]
        for pname, (start, end) in PERIODS.items():
            rows = []
            for sname, strat, mp in TARGETS:
                for label, cost, nxt in SCENARIOS[m]:
                    cfg = replace(MARKETS[m], spread=cost, exec_next_open=nxt)
                    res = run_backtest(
                        ind,
                        strat,
                        cfg,
                        max_positions=mp,
                        min_order=0,
                        excluded=excluded,
                        start=start,
                        end=end,
                    )
                    s = summarize(res)
                    lo, hi = mean_ci(res.trades)
                    rows.append(
                        {
                            "戦略": sname,
                            "証券会社・コスト（片道）": label,
                            "取引数": s["取引数"],
                            "勝率": f"{s['勝率']:.1%}",
                            "平均リターン": p(s["平均リターン"], 2),
                            "95%区間": f"{p(lo, 2)}〜{p(hi, 2)}",
                            "PF": f"{s['PF']:.2f}",
                            "年率": p(s["年率"]),
                            "最大DD": p(s["最大DD"]),
                        }
                    )
            for name, eq in [
                (
                    f"{MARKETS[m].benchmark} 保有",
                    benchmark_equity(ind, MARKETS[m].benchmark, start, end),
                ),
                ("全銘柄 均等保有", universe_equal_weight(ind, start, end)),
            ]:
                rows.append({"戦略": name, "年率": p(cagr(eq)), "最大DD": p(max_drawdown(eq))})
            table = pd.DataFrame(rows).astype(object).fillna("")
            out += [f"### 手数料の差: {pname}", "", table.to_markdown(index=False), ""]

        # 1株単位の制約
        last = ind.groupby("ticker").tail(1)
        rows = []
        for sname, strat, mp in TARGETS:
            for cap in [*CAPITALS, None]:
                cfg = replace(
                    MARKETS[m],
                    spread=SBI[m][1],
                    exec_next_open=True,
                    whole_shares=cap is not None,
                    lot_fx=fx,
                )
                res = run_backtest(
                    ind,
                    strat,
                    cfg,
                    capital=cap or 10_000,
                    max_positions=mp,
                    min_order=0,
                    excluded=excluded,
                )
                s = summarize(res)
                slot = (cap or 0) / mp
                rows.append(
                    {
                        "戦略": sname,
                        "資金": f"{cap:,}円" if cap else "端株可（参考）",
                        "今買える銘柄": f"{(last['close'] * fx <= slot).mean():.0%}"
                        if cap
                        else "100%",
                        "取引数": s["取引数"],
                        "勝率": f"{s['勝率']:.1%}" if s["取引数"] else "",
                        "平均リターン": p(s["平均リターン"], 2) if s["取引数"] else "",
                        "投資比率": f"{s['投資比率']:.0%}",
                        "年率": p(s["年率"]),
                        "最大DD": p(s["最大DD"]),
                    }
                )
        out += [
            f"### 1株単位の制約（{SBI[m][0]}、片道{SBI[m][1]:.2%}、全期間）",
            "",
            pd.DataFrame(rows).to_markdown(index=False),
            "",
        ]
    conn.close()
    header = [
        f"# PayPay証券と SBI証券の比較（{date.today():%Y-%m-%d}）",
        "",
        "- 「手数料の差」は端株可・最低注文なしにそろえ、同じ売買にコストだけ変えて当てた結果",
        "- 約定は日米とも翌営業日の始値（「前回の前提」だけは、その日の終値）",
        "- 滑り0.1%は、SBI の方を有利に見積もりすぎないための想定（実測ではない）",
        "- 95%区間は、1取引の平均リターンの信頼区間（エントリー月単位のブートストラップ）",
        f"- 1株単位の検証の為替は1ドル={USDJPY}円で固定。為替変動・税金・配当は考えない",
        "- 銘柄は今の PayPay証券の取扱銘柄のため、生存者バイアス・選定バイアスがある",
        "",
    ]
    path = PROJECT_ROOT / "docs" / "backtests" / f"{date.today():%Y-%m-%d}_broker-compare.md"
    path.write_text("\n".join(header + out), encoding="utf-8")
    print("\n".join(out))
    print(f"レポート: {path.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
