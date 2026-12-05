"""テクニカル指標の計算。

どの関数も1銘柄分の Series / DataFrame（日付順）を受け取る。
複数銘柄をまとめて計算するときは add_indicators() を使う。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(close: pd.Series, n: int) -> pd.Series:
    """単純移動平均（過去 n 日の終値の平均）。"""
    return close.rolling(n, min_periods=n).mean()


def rsi(close: pd.Series, n: int) -> pd.Series:
    """RSI（0〜100）。直近 n 日の上昇幅と下落幅の比率。低いほど「売られすぎ」。

    平均の取り方は Wilder の方法（指数移動平均、alpha = 1/n）。
    """
    diff = close.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    down = (-diff).clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / down
    out = 100 - 100 / (1 + rs)
    # 下落が一度もない期間は 100
    return out.where(down != 0, 100.0).where(up.notna())


def atr(df: pd.DataFrame, n: int) -> pd.Series:
    """ATR（1日あたりの平均的な値幅）。損切りの幅を決めるのに使う。"""
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def add_indicators(prices: pd.DataFrame) -> pd.DataFrame:
    """戦略で使う指標を、全銘柄分まとめて列として追加する。

    prices: db.load_prices() の戻り値（ticker, date, open, high, low, close, volume, ...）
    """
    prices = prices.sort_values(["ticker", "date"]).reset_index(drop=True)
    out = []
    for _, g in prices.groupby("ticker", sort=False):
        g = g.copy()
        c = g["close"]
        g["sma5"] = sma(c, 5)
        g["sma25"] = sma(c, 25)
        g["sma75"] = sma(c, 75)
        g["sma200"] = sma(c, 200)
        g["sma75_slope"] = g["sma75"] / g["sma75"].shift(20) - 1  # 20日前と比べた傾き
        g["rsi2"] = rsi(c, 2)
        g["rsi14"] = rsi(c, 14)
        g["atr14"] = atr(g, 14)
        g["high20"] = g["high"].rolling(20).max().shift(1)  # 前日までの20日高値
        g["low10"] = g["low"].rolling(10).min().shift(1)  # 前日までの10日安値
        g["vol20"] = g["volume"].rolling(20).mean().shift(1)  # 前日までの20日平均出来高
        g["vol_ratio"] = g["volume"] / g["vol20"]
        g["turnover20"] = (g["close"] * g["volume"]).rolling(20).mean()  # 平均売買代金
        g["ret1"] = c.pct_change(fill_method=None)
        # モメンタム（過去の上昇率）。配当込みの adj_close で測る
        a = g["adj_close"]
        g["mom126"] = a / a.shift(126) - 1  # 過去6か月
        g["mom252_21"] = a.shift(21) / a.shift(252) - 1  # 過去12か月（直近1か月を除く）
        g["vol126"] = a.pct_change(fill_method=None).rolling(126).std()  # 過去6か月の値動きの大きさ
        # 当時の実際の株価 = 分割調整済みの株価 × raw_factor（その日より後の分割比率の積）
        split = g["split"].fillna(0).replace(0, 1.0)
        g["raw_factor"] = split[::-1].cumprod()[::-1] / split
        g["rows"] = np.arange(1, len(g) + 1)  # その日までのデータ日数
        out.append(g)
    return pd.concat(out, ignore_index=True)
