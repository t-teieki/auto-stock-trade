"""戦略をバックテストし、結果を表示して docs/backtests/ にレポートを書き出す。

    uv run python scripts/backtest.py                      # 両市場・全戦略
    uv run python scripts/backtest.py --market JP --strategy A C12
    uv run python scripts/backtest.py --max-positions 2 --no-report

戦略D（ETF 1本を持つ）は --max-positions に関係なく1銘柄で動かす。

期間は「学習期間（〜2022年）」と「検証期間（2023年〜）」に分けて集計する。
戦略やパラメータは学習期間の成績で選び、検証期間で崩れないかを確かめる（アウトオブサンプル）。
"""

from __future__ import annotations

import argparse
import sys
from datetime import date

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
from auto_stock_trade.strategies import STRATEGIES
from auto_stock_trade.universe import load_universe

PERIODS = {
    "全期間": (None, None),
    "学習(〜2022)": (None, "2022-12-31"),
    "検証(2023〜)": ("2023-01-01", None),
}


def fmt(row: dict) -> dict:
    pct = ["トータル", "年率", "最大DD", "投資比率", "勝率", "平均リターン", "平均利益", "平均損失"]
    out = {}
    for k, v in row.items():
        if k in pct and isinstance(v, float):
            out[k] = f"{v:+.1%}" if k not in ("投資比率", "勝率") else f"{v:.0%}"
        elif k in ("シャープ", "PF") and isinstance(v, float):
            out[k] = f"{v:.2f}"
        elif k == "平均保有日数" and isinstance(v, float):
            out[k] = f"{v:.1f}"
        elif k == "最終資産":
            continue
        else:
            out[k] = v
    return out


def bench_row(name: str, eq: pd.Series) -> dict:
    daily = eq.pct_change().dropna()
    return {
        "戦略": name,
        "トータル": float(eq.iloc[-1] / eq.iloc[0] - 1),
        "年率": cagr(eq),
        "最大DD": max_drawdown(eq),
        "シャープ": float(daily.mean() / daily.std() * (252**0.5)),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="戦略のバックテスト")
    parser.add_argument("--market", choices=["JP", "US", "all"], default="all")
    parser.add_argument("--strategy", nargs="+", choices=[*STRATEGIES, "all"], default=["all"])
    parser.add_argument(
        "--name", help="レポートのファイル名（日付の後ろ）。省略時は戦略名をつなげる"
    )
    parser.add_argument("--max-positions", type=int, default=3)
    parser.add_argument("--capital", type=float, default=10_000)
    parser.add_argument("--no-market-filter", action="store_true")
    parser.add_argument("--no-report", action="store_true", help="レポートを書き出さない")
    args = parser.parse_args()

    uni = load_universe()
    conn = db.connect(db_path())
    excluded = excluded_tickers(conn)
    markets = ["JP", "US"] if args.market == "all" else [args.market]
    strategies = list(STRATEGIES) if "all" in args.strategy else args.strategy

    sections: list[str] = []
    for m in markets:
        cfg = MARKETS[m]
        tickers = uni.loc[uni["market"] == m, "yf_ticker"].tolist()
        ind = add_indicators(db.load_prices(conn, tickers))
        lines = [
            f"## {m}（スプレッド片道 {cfg.spread:.1%}、同時保有 最大{args.max_positions}銘柄）"
        ]
        print("\n" + lines[0])
        for pname, (start, end) in PERIODS.items():
            rows = []
            for key in strategies:
                strat = STRATEGIES[key]
                res = run_backtest(
                    ind,
                    strat,
                    cfg,
                    capital=args.capital,
                    max_positions=getattr(strat, "max_positions", None) or args.max_positions,
                    excluded=excluded,
                    start=start,
                    end=end,
                    use_market_filter=not args.no_market_filter,
                )
                rows.append({"戦略": strat.name} | summarize(res))
            rows.append(
                bench_row(f"{cfg.benchmark} 保有", benchmark_equity(ind, cfg.benchmark, start, end))
            )
            rows.append(bench_row("全銘柄 均等保有", universe_equal_weight(ind, start, end)))
            table = pd.DataFrame([fmt(r) for r in rows]).drop(columns=["期間"], errors="ignore")
            table = table.astype(object).fillna("")
            print(f"\n[{pname}]")
            print(table.to_string(index=False))
            lines += [f"\n### {pname}\n", table.to_markdown(index=False)]
        sections.append("\n".join(lines))
    conn.close()

    if not args.no_report:
        name = args.name or "-".join(strategies)
        out = PROJECT_ROOT / "docs" / "backtests" / f"{date.today():%Y-%m-%d}_{name}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        header = [
            f"# バックテスト結果（{date.today():%Y-%m-%d}）",
            "",
            f"- 戦略: {', '.join(STRATEGIES[k].name for k in strategies)}（パラメータは初期値）",
            f"- 初期資金 {args.capital:,.0f}、同時保有 最大{args.max_positions}銘柄、"
            f"相場全体フィルタ {'なし' if args.no_market_filter else 'あり'}"
            "（戦略DはETF 1本のみ）",
            "- 約定: 日本株は翌営業日の始値、米国株はその日の終値。スプレッドは往復分を計上",
            "- 為替は考慮していない。銘柄マスタは現在の取扱銘柄のため生存者バイアスがある",
            "  （「全銘柄 均等保有」と比べて評価する）",
            f"- 品質チェックで除外した銘柄: {', '.join(sorted(excluded)) or 'なし'}",
            "",
        ]
        body = "\n".join(header) + "\n" + "\n\n".join(sections) + "\n"
        out.write_text(body, encoding="utf-8")
        print(f"\nレポート: {out.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
