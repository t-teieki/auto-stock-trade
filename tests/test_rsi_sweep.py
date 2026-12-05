import importlib.util
import sys

import numpy as np
import pandas as pd
import pytest

from auto_stock_trade import PROJECT_ROOT
from auto_stock_trade.indicators import rsi as rsi_series

spec = importlib.util.spec_from_file_location(
    "rsi_sweep", PROJECT_ROOT / "scripts" / "experiments" / "rsi_sweep.py"
)
rs = importlib.util.module_from_spec(spec)
sys.modules["rsi_sweep"] = rs  # dataclass の定義に必要
spec.loader.exec_module(rs)


def closes(n=300):
    rng = np.random.default_rng(0)
    idx = pd.bdate_range("2020-01-01", periods=n)
    return pd.DataFrame({"A": 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))}, idx)


def test_rsi_matches_indicators():
    c = closes()
    for n in (2, 14):
        np.testing.assert_allclose(rs.rsi(c, n)["A"], rsi_series(c["A"], n), equal_nan=True)


def test_settings_unique_and_horizon():
    s = rs.settings()
    assert len({x.label for x in s}) == len(s) == 78
    assert rs.Setting("逆張り", 14, 30, False, None, 20).horizon == "短期"
    assert rs.Setting("逆張り", 14, 30, False, None, 60).horizon == "中期"


@pytest.mark.parametrize(
    "s",
    [
        rs.Setting("逆張り", 14, 40, True, 50, 5),
        rs.Setting("順張り", 14, 50, False, 45, 120),
    ],
)
def test_signals_use_no_future_data(s):
    c = closes()
    ok = c > 0

    def run(x):
        ma = x.rolling(200, min_periods=200).mean()
        return rs.signals(s, {"C": x}, ok.loc[x.index], ma)

    full = run(c)
    cut = run(c.iloc[:250])
    for a, b in zip(full, cut, strict=True):
        pd.testing.assert_frame_equal(a.iloc[:250], b, check_freq=False)


def test_momentum_signal_only_on_cross():
    c = closes()
    buy, _, _ = rs.signals(rs.Setting("順張り", 14, 50, False, 45, 120), {"C": c}, c > 0, c)
    r = rs.rsi(c, 14)["A"]
    for t in np.flatnonzero(buy["A"]):
        assert r.iloc[t] > 50 >= r.iloc[t - 1]
