"""銘柄マスタ（data/universe.csv）の読み込み。

CSV は scripts/update_universe.py で PayPay証券の公式サイトから作り直す。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from auto_stock_trade import DATA_DIR

UNIVERSE_CSV = DATA_DIR / "universe.csv"


def load_universe(path: Path = UNIVERSE_CSV, *, enabled_only: bool = True) -> pd.DataFrame:
    """銘柄マスタを読み込む。

    enabled_only=True のときは、スイングトレードの対象（enabled=1）だけを返す。
    """
    df = pd.read_csv(
        path,
        dtype={"code": str, "yf_ticker": str, "course": str},
        keep_default_na=False,
    )
    for col in ("nisa", "leveraged", "enabled"):
        df[col] = df[col].astype(int).astype(bool)
    if enabled_only:
        df = df[df["enabled"]].reset_index(drop=True)
    return df
