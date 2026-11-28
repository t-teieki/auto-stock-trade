"""株価データの品質チェック。

問題を severity で2段階に分ける。
- error: そのまま戦略に使うと結果を誤らせる → シグナル判定・バックテストから除外する
- warn : 注意して使う（戦略側で必要に応じて除外する）

結果は DB の data_quality テーブルに保存し、excluded_tickers() で除外対象を取り出せる。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Thresholds:
    min_rows_error: int = 60  # これ未満は指標がほとんど計算できない
    min_rows_warn: int = 250  # 約1年。200日移動平均などを使うにはこれくらい必要
    stale_days: int = 5  # 市場の最新日から、この営業日数より古ければ更新が止まっている
    gap_ratio: float = 0.02  # 上場期間中の営業日のうち、欠けている割合
    max_gap_days: int = 5  # 連続で欠けている営業日数
    # 1日の終値の変化率がこれを超えたら「極端な値動き」。
    # 日本株は値幅制限があるため、これを超えるのはほぼ分割の調整漏れ
    extreme_move: dict[str, float] | None = None
    flat_run_days: int = 5  # 出来高0・終値変わらずがこの日数続いたら売買停止などの疑い
    zero_volume_ratio: float = 0.05  # 直近1年で出来高0の日の割合
    # 分割の調整漏れの疑いを error にする市場。米国株は ±50% の値動きが実際に起きるうえ
    # （決算・治験結果など）、Yahoo の分割データも正確なので warn にとどめる
    split_suspect_markets: tuple[str, ...] = ("JP",)

    def move_limit(self, market: str) -> float:
        limits = self.extreme_move or {"JP": 0.35, "US": 0.5}
        return limits.get(market, 0.5)


SPLIT_FACTORS = np.array([k for k in range(2, 11)] + [1 / k for k in range(2, 11)])

ISSUE_COLUMNS = ["ticker", "market", "check_name", "severity", "detail"]


def _market_calendar(df: pd.DataFrame) -> pd.DatetimeIndex:
    """その市場の営業日。上場中の銘柄の3割以上にデータがある日を営業日とみなす。"""
    counts = df.groupby("date").size()
    span = df.groupby("ticker")["date"].agg(["min", "max"])
    dates = counts.index.values
    starts = np.sort(span["min"].values)
    ends = np.sort(span["max"].values)
    active = np.searchsorted(starts, dates, side="right") - np.searchsorted(ends, dates)
    is_trading = counts.values >= np.maximum(1, 0.3 * active)
    return pd.DatetimeIndex(counts.index[is_trading])


def check_prices(
    prices: pd.DataFrame,
    markets: dict[str, str],
    th: Thresholds | None = None,
) -> pd.DataFrame:
    """品質チェックを行い、問題の一覧を返す。

    prices: db.load_prices() の戻り値（date は datetime）
    markets: ティッカー → 市場（JP / US）
    """
    th = th or Thresholds()
    issues: list[dict] = []

    def add(ticker: str, market: str, name: str, severity: str, detail: str) -> None:
        issues.append(
            {
                "ticker": ticker,
                "market": market,
                "check_name": name,
                "severity": severity,
                "detail": detail,
            }
        )

    prices = prices.assign(market=prices["ticker"].map(markets)).dropna(subset=["market"])
    for market, mdf in prices.groupby("market"):
        market = str(market)
        cal = _market_calendar(mdf)
        latest = cal.max()
        one_year_ago = latest - pd.Timedelta(days=365)

        for ticker, g in mdf.groupby("ticker"):
            ticker = str(ticker)
            g = g.sort_values("date")
            n = len(g)
            first, last = g["date"].iloc[0], g["date"].iloc[-1]

            # 1. 履歴の長さ
            if n < th.min_rows_error:
                add(ticker, market, "short_history", "error", f"{n}日分（{first:%Y-%m-%d}〜）")
            elif n < th.min_rows_warn:
                add(ticker, market, "short_history", "warn", f"{n}日分（{first:%Y-%m-%d}〜）")

            # 2. 更新が止まっている
            behind = int(((cal > last) & (cal <= latest)).sum())
            if behind > th.stale_days:
                add(
                    ticker,
                    market,
                    "stale",
                    "error",
                    f"最終日 {last:%Y-%m-%d}（市場の最新日より{behind}営業日古い）",
                )

            # 3. 欠けている営業日
            expected = cal[(cal >= first) & (cal <= last)]
            missing = expected.difference(pd.DatetimeIndex(g["date"]))
            if len(expected) and len(missing):
                pos = np.flatnonzero(expected.isin(missing))
                runs = np.split(pos, np.flatnonzero(np.diff(pos) != 1) + 1)
                longest = max(len(r) for r in runs)
                ratio = len(missing) / len(expected)
                if ratio > th.gap_ratio or longest > th.max_gap_days:
                    add(
                        ticker,
                        market,
                        "gaps",
                        "warn",
                        f"欠け {len(missing)}日（{ratio:.1%}）、最長 {longest}日連続",
                    )

            # 4. OHLC の整合性（高値 >= 始値・終値 >= 安値）
            body_hi = g[["open", "close"]].max(axis=1)
            body_lo = g[["open", "close"]].min(axis=1)
            bad = (g["high"] < body_hi * (1 - 1e-6)) | (g["low"] > body_lo * (1 + 1e-6))
            bad |= g["high"] < g["low"]
            if bad.any():
                add(ticker, market, "ohlc_inconsistent", "warn", f"{int(bad.sum())}日")

            # 5. 極端な値動き・分割の調整漏れの疑い
            ratio_s = g["close"] / g["close"].shift(1)
            jump = (ratio_s - 1).abs() > th.move_limit(market)
            for idx in g.index[jump.fillna(False)]:
                r = float(ratio_s.loc[idx])
                d = g.at[idx, "date"]
                near_split = np.any(np.abs(r / SPLIT_FACTORS - 1) < 0.03)
                if near_split and market in th.split_suspect_markets:
                    add(
                        ticker,
                        market,
                        "suspect_unadjusted_split",
                        "error",
                        f"{d:%Y-%m-%d} 終値が前日の{r:.3f}倍（分割の比率に近い。調整漏れの疑い）",
                    )
                else:
                    add(
                        ticker,
                        market,
                        "extreme_move",
                        "warn",
                        f"{d:%Y-%m-%d} 終値が前日の{r:.3f}倍",
                    )

            # 6. 出来高0・終値が変わらない日が続く（売買停止などの疑い）
            flat = (g["volume"].fillna(0) == 0) & (g["close"] == g["close"].shift(1))
            run_id = (~flat).cumsum()
            run_len = flat.groupby(run_id).sum()
            if (run_len >= th.flat_run_days).any():
                add(
                    ticker,
                    market,
                    "flat_zero_volume",
                    "warn",
                    f"最長 {int(run_len.max())}日連続で出来高0・終値変わらず",
                )

            # 7. 流動性（直近1年で出来高0の日の割合）
            recent = g[g["date"] > one_year_ago]
            if len(recent):
                zero_ratio = float((recent["volume"].fillna(0) == 0).mean())
                if zero_ratio > th.zero_volume_ratio:
                    add(
                        ticker,
                        market,
                        "illiquid",
                        "warn",
                        f"直近1年で出来高0の日が {zero_ratio:.1%}",
                    )

    return pd.DataFrame(issues, columns=ISSUE_COLUMNS)


def save_issues(conn: sqlite3.Connection, issues: pd.DataFrame) -> None:
    """チェック結果で data_quality テーブルを入れ替える。"""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    conn.execute("DELETE FROM data_quality")
    conn.executemany(
        "INSERT INTO data_quality (ticker, market, check_name, severity, detail, checked_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [(*row, now) for row in issues[ISSUE_COLUMNS].itertuples(index=False, name=None)],
    )
    conn.commit()


def excluded_tickers(conn: sqlite3.Connection) -> set[str]:
    """severity=error の問題がある銘柄（シグナル判定・バックテストから除外する）。"""
    rows = conn.execute("SELECT DISTINCT ticker FROM data_quality WHERE severity = 'error'")
    return {r[0] for r in rows}
