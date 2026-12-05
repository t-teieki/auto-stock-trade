"""売買戦略の定義（D-06）。

戦略は「その日の終値で判定し、翌営業日に発注する」前提で書く。
- entry_mask: 買いの条件を満たす行（全銘柄・全日付をまとめて判定）
- entry_score: 候補が多いときの優先順位（大きいほど優先）
- stop_price: 損切りライン（買いを判定した日の値から決める）
- exit_reason: 保有中の銘柄を売る理由（なければ None）
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass
class Position:
    ticker: str
    shares: float
    cost: float  # 1株あたりの買付単価（スプレッド込み）
    entry_date: pd.Timestamp
    signal_close: float  # 買いを判定した日の終値
    stop: float
    days: int = 0  # 保有した営業日数
    peak: float = 0.0  # 保有中の最高値（終値）


@dataclass(frozen=True)
class PullbackStrategy:
    """戦略A: 押し目買い。上昇トレンド中に一時的に売られた銘柄を買い、反発したら売る。"""

    name: str = "A_押し目買い"
    rsi_entry: float = 10.0  # RSI(2) がこれ未満で「売られすぎ」
    stop_atr: float = 2.5  # 損切り = 判定日の終値 − ATR × これ
    max_hold: int = 10  # この営業日数で売る（時間切れ）

    def entry_mask(self, df: pd.DataFrame) -> pd.Series:
        return (
            (df["close"] > df["sma75"])  # 上昇トレンド（75日線より上）
            & (df["sma75_slope"] > 0)  # 75日線が上向き
            & (df["rsi2"] < self.rsi_entry)  # 一時的に売られすぎ
        )

    def entry_score(self, df: pd.DataFrame) -> pd.Series:
        return -df["rsi2"]  # より売られている銘柄を優先

    def stop_price(self, row: pd.Series) -> float:
        return float(row["close"] - self.stop_atr * row["atr14"])

    def exit_reason(self, row: pd.Series, pos: Position) -> str | None:
        if row["close"] <= pos.stop:
            return "損切り"
        if row["close"] > row["sma5"]:
            return "反発（5日線を回復）"
        if pos.days >= self.max_hold:
            return "時間切れ"
        return None


@dataclass(frozen=True)
class BreakoutStrategy:
    """戦略B: ブレイクアウト。20日高値を出来高を伴って更新した銘柄を買い、トレンドが続く間持つ。"""

    name: str = "B_ブレイクアウト"
    vol_ratio_min: float = 1.5  # 出来高が20日平均のこの倍以上
    stop_atr: float = 2.0
    max_hold: int = 60

    def entry_mask(self, df: pd.DataFrame) -> pd.Series:
        return (
            (df["close"] > df["high20"])  # 前日までの20日高値を終値で更新
            & (df["vol_ratio"] >= self.vol_ratio_min)  # 出来高を伴う
            & (df["close"] > df["sma75"])
            & (df["sma75_slope"] > 0)
        )

    def entry_score(self, df: pd.DataFrame) -> pd.Series:
        return df["vol_ratio"]

    def stop_price(self, row: pd.Series) -> float:
        return float(row["close"] - self.stop_atr * row["atr14"])

    def exit_reason(self, row: pd.Series, pos: Position) -> str | None:
        if row["close"] <= pos.stop:
            return "損切り"
        if row["close"] < row["low10"]:
            return "トレンド終了（10日安値を割った）"
        if pos.days >= self.max_hold:
            return "時間切れ"
        return None


def month_start_flags(df: pd.DataFrame, min_share: float = 0.3, nth: int = 0) -> pd.Series:
    """各月の最初の営業日（nth=5 なら、その5営業日後）の行なら True。

    営業日は「その日にデータがある銘柄が、最多の日の min_share 以上ある日」とする
    （一部の銘柄だけに混じった休日のデータを営業日と見なさないため）。
    """
    counts = df.groupby("date").size()
    cal = pd.DatetimeIndex(counts.index[counts >= counts.max() * min_share])
    firsts = (
        cal.to_series().groupby(cal.to_period("M")).apply(lambda s: s.iloc[min(nth, len(s) - 1)])
    )
    return df["date"].isin(firsts.values)


@dataclass(frozen=True)
class MomentumStrategy:
    """戦略C: モメンタム・ローテーション。

    月に1回（月初の営業日）、過去によく上がった銘柄の順位をつけ、上位の銘柄を持つ。
    持っている銘柄は順位が keep_rank 位より下がるまで売らない（売買の回数を減らすため）。
    新しく買うのは、持っていない銘柄のうち順位がいちばん高いもの。

    下落を抑えるためのオプション（Q12）:
    - vol_adjust: 上昇率を値動きの大きさで割った値で順位をつける（荒い銘柄を選びにくくする）
    - trail_stop: 買った後の最高値（終値）からこの割合下がったら、月初を待たずに売る
    - regime_exit: 基準ETFが200日線を割ったら、月初を待たずに全部売る
    """

    name: str = "C_モメンタム"
    mom_col: str = "mom252_21"  # 順位づけに使うモメンタム
    keep_rank: int = 10
    vol_adjust: bool = False
    trail_stop: float | None = None
    regime_exit: bool = False
    rebalance_day: int = 0  # 月初から何営業日後に入れ替えるか

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        df["rebalance"] = month_start_flags(df, nth=self.rebalance_day)
        score = df[self.mom_col]
        if self.vol_adjust:
            score = score / df["vol126"]
        ok = df["eligible"] & score.notna()
        df["mom_score"] = score
        df["mom_rank"] = score.where(ok).groupby(df["date"]).rank(ascending=False, method="first")
        return df

    def entry_mask(self, df: pd.DataFrame) -> pd.Series:
        return (
            df["rebalance"]
            & (df["mom_rank"] <= self.keep_rank)
            & (df[self.mom_col] > 0)  # 上がっていない銘柄は買わない
            & (df["close"] > df["sma200"])  # 長期の上昇トレンド中
        )

    def entry_score(self, df: pd.DataFrame) -> pd.Series:
        return df["mom_score"]

    def stop_price(self, row: pd.Series) -> float:
        return 0.0  # 損切りラインは使わない（trail_stop は買った後の最高値から測る）

    def exit_reason(self, row: pd.Series, pos: Position) -> str | None:
        if self.regime_exit and not row["market_ok"]:
            return "相場全体が200日線を割った"
        if self.trail_stop and row["close"] < pos.peak * (1 - self.trail_stop):
            return f"高値から{self.trail_stop:.0%}下落"
        if not row["rebalance"]:
            return None
        rank = row["mom_rank"]
        if pd.isna(rank) or rank > self.keep_rank:
            return f"順位が{self.keep_rank}位より下がった"
        if row[self.mom_col] <= 0:
            return "モメンタムがマイナス"
        return None


@dataclass(frozen=True)
class TrendETFStrategy:
    """戦略D: 指数ETFのトレンド追随。

    基準ETF（日本株 1321.T、米国株 SPY）が200日線より上なら持ち、下なら現金にする。
    monthly=True なら判定は月初の営業日だけ（売買の回数を減らす）。
    band は200日線の上下に置く「遊び」。線の近くで売り買いを繰り返すのを防ぐ。
    """

    name: str = "D_ETFトレンド"
    monthly: bool = False
    band: float = 0.0
    max_positions: int = 1  # ETF を1本だけ持つ

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        df["rebalance"] = month_start_flags(df) if self.monthly else True
        return df

    def entry_mask(self, df: pd.DataFrame) -> pd.Series:
        return df["is_benchmark"] & df["rebalance"] & (df["close"] > df["sma200"] * (1 + self.band))

    def entry_score(self, df: pd.DataFrame) -> pd.Series:
        return pd.Series(0.0, index=df.index)

    def stop_price(self, row: pd.Series) -> float:
        return 0.0

    def exit_reason(self, row: pd.Series, pos: Position) -> str | None:
        if row["rebalance"] and row["close"] < row["sma200"] * (1 - self.band):
            return "200日線を割った"
        return None


STRATEGIES = {
    "A": PullbackStrategy(),
    "B": BreakoutStrategy(),
    "C6": MomentumStrategy(name="C_モメンタム6か月", mom_col="mom126"),
    "C12": MomentumStrategy(name="C_モメンタム12-1か月", mom_col="mom252_21"),
    "D": TrendETFStrategy(name="D_ETFトレンド日次"),
    "D2": TrendETFStrategy(name="D_ETFトレンド日次_遊び2%", band=0.02),
    "DM": TrendETFStrategy(name="D_ETFトレンド月次", monthly=True),
}
