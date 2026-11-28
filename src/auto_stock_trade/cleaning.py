"""取得した株価データの補正（1銘柄分、日付順の DataFrame を受け取る）。

Yahoo のデータには、実データで次のような誤りが見つかった（2026-11-28）。
取得のたびに、保存する前にこの順で補正する。

1. 一時的な異常値（スパイク）: 1321.T 2026-10-05〜06 は、存在しない 1:100 分割が記録され、
   2日間だけ株価が 1/100 になっていた。1489.T 2024-01-17〜18 も同様（1:30）。
   → 株価が3倍以上（1/3以下）に跳ねて、数日以内に元の水準へ戻った行を削除する
2. 先頭のゴミデータ: 7564.T（ワークマン）は 2018-10 より前の476日間、出来高0・終値が
   一定の値が入っていた。1489.T の先頭2日も出来高0で、水準が30倍違った。
   → 出来高0の行だけが続いたあとに3倍以上の段差があれば、段差より前を削除する
3. 分割の調整漏れ: 8227.T（しまむら）2026-02 の 1:3 分割は、分割の記録日（2/19）と株価が
   変わった日（2/18）が1日ずれ、それより前の株価が調整されていなかった。
   → 株価が「1/分割比率」倍の段差になり、前後数日に分割の記録があり、その後も段差が
     戻らなければ、段差より前の株価を分割比率で割る（出来高は掛ける）。
     スピンオフを表す 1.0x 倍の記録（GE・IBM・PFE など）は対象外

正しいデータには該当する形が現れないので、何も変わらない。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PRICE_COLS = ["open", "high", "low", "close", "adj_close"]

BIG_JUMP = 3.0  # スパイク・ゴミデータとみなす段差（倍率）
SPIKE_MAX_ROWS = 5  # スパイクが続く最大の行数
SPIKE_RETURN_TOL = 0.15  # 元の水準に「戻った」とみなす範囲

SPLIT_SEARCH_ROWS = 3  # 分割の記録と株価の段差が、この行数以内ならずれとみなす
SPLIT_MATCH_TOL = 0.03  # 段差と分割比率の一致の許容範囲
SPLIT_PERSIST_ROWS = 5  # 段差が戻らないことを確かめる行数
SPLIT_PERSIST_TOL = 0.3
# 補正の対象にする分割比率。Yahoo はスピンオフ（例: IBM→Kyndryl）も 1.046 のような
# 分割比率として記録するが、これは通常の値動きと区別できないので対象外にする
SPLIT_MIN_FACTOR = 1.5


def _is_big_jump(ratio: float) -> bool:
    return ratio >= BIG_JUMP or ratio <= 1 / BIG_JUMP


def remove_spikes(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    close = df["close"].to_numpy(dtype=float)
    drop: set[int] = set()
    notes: list[str] = []
    i = 1
    while i < len(df):
        if _is_big_jump(close[i] / close[i - 1]):
            for k in range(i + 1, min(i + SPIKE_MAX_ROWS, len(df) - 1) + 1):
                if abs(close[k] / close[i - 1] - 1) < SPIKE_RETURN_TOL:
                    drop.update(range(i, k))
                    notes.append(f"異常値を削除 {df['date'].iloc[i]}〜{df['date'].iloc[k - 1]}")
                    i = k
                    break
        i += 1
    if not drop:
        return df, []
    keep = [j for j in range(len(df)) if j not in drop]
    return df.iloc[keep].reset_index(drop=True), notes


def trim_leading_junk(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    close = df["close"].to_numpy(dtype=float)
    zero = df["volume"].fillna(0).to_numpy() == 0
    cut = 0
    for i in range(1, len(df)):
        if not zero[i - 1]:
            break  # 出来高のある行が出てきたら、それ以降は先頭のゴミではない
        if _is_big_jump(close[i] / close[i - 1]):
            cut = i
    if cut == 0:
        return df, []
    note = f"先頭のゴミデータを削除 {df['date'].iloc[0]}〜{df['date'].iloc[cut - 1]}（{cut}行）"
    return df.iloc[cut:].reset_index(drop=True), [note]


def repair_split_misalignment(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    splits = df["split"].to_numpy(dtype=float)
    real = (splits >= SPLIT_MIN_FACTOR) | ((splits > 0) & (splits <= 1 / SPLIT_MIN_FACTOR))
    if not real.any():
        return df, []
    df = df.reset_index(drop=True).copy()
    df[PRICE_COLS] = df[PRICE_COLS].astype(float)
    df["volume"] = df["volume"].astype(float)
    close = df["close"].to_numpy(dtype=float).copy()
    notes: list[str] = []
    split_rows = np.flatnonzero(real)
    used: set[int] = set()  # 1つの分割記録で補正するのは1回だけ
    for i in range(1, len(df)):
        later = close[min(i + SPLIT_PERSIST_ROWS, len(df) - 1)]
        if abs(later / close[i] - 1) > SPLIT_PERSIST_TOL:
            continue  # 段差がすぐ戻る → 分割ではない
        for j in split_rows[np.abs(split_rows - i) <= SPLIT_SEARCH_ROWS]:
            if j in used:
                continue
            factor = splits[j]
            if abs(close[i] / close[i - 1] * factor - 1) < SPLIT_MATCH_TOL:
                df.loc[: i - 1, PRICE_COLS] = df.loc[: i - 1, PRICE_COLS] / factor
                df.loc[: i - 1, "volume"] = df.loc[: i - 1, "volume"] * factor
                close[:i] /= factor
                used.add(int(j))
                notes.append(f"分割の調整漏れを補正 {df.at[i, 'date']}（比率 {factor:g}）")
                break
    return df, notes


def clean_prices(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """上の3つの補正を順に行う。戻り値は（補正後のデータ, 行った補正の説明）。"""
    df = df.sort_values("date").reset_index(drop=True)
    notes: list[str] = []
    for step in (remove_spikes, trim_leading_junk, repair_split_misalignment):
        df, n = step(df)
        notes += n
    return df, notes
