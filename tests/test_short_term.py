import importlib.util

import numpy as np
import pandas as pd
import pytest

from auto_stock_trade import PROJECT_ROOT

spec = importlib.util.spec_from_file_location(
    "short_term", PROJECT_ROOT / "scripts" / "experiments" / "short_term.py"
)
st = importlib.util.module_from_spec(spec)
spec.loader.exec_module(st)

IDX = pd.bdate_range("2024-01-01", periods=6)


def frame(v, idx=IDX):
    return pd.DataFrame({"A": np.array(v)}, idx[: len(v)])


def prices():
    return {
        "O": frame([100.0, 101, 102, 103, 104, 105]),
        "L": frame([99.0, 95, 101, 102, 103, 104]),
        "C": frame([100.0, 102, 103, 104, 105, 106]),
    }


def test_hold_trades_enters_and_exits_on_next_open():
    sig = frame([True, False, False, False, False, False])
    ex = frame([False, False, True, False, False, False])
    tr = st.hold_trades(prices(), sig, ex, 10, frame([0.0] * 6))
    r = tr.iloc[0]
    assert (r.et, r.entry, r.xt, r.exit) == (1, 101, 3, 103)


def test_hold_trades_time_limit():
    sig = frame([True] + [False] * 5)
    tr = st.hold_trades(prices(), sig, frame([False] * 6), 2, frame([0.0] * 6))
    assert tr.iloc[0].xt == 3  # 2日保有して、その翌日の寄付で売る


def test_limit_fills_only_below():
    sig = frame([True] + [False] * 5)
    ex = frame([False, True, False, False, False, False])
    args = (prices(), sig, ex, 10, frame([0.0] * 6))
    hit = st.hold_trades(*args, limit=frame([97.0] * 6))
    assert hit.iloc[0].entry == 97 and hit.iloc[0].ep == st.MID
    assert st.hold_trades(*args, limit=frame([95.0] * 6)).empty  # 安値と同じ値では約定しない


def test_portfolio_day_trade_costs():
    d = prices()
    tr = st.grid_trades(
        frame([False, True, False, False, False, False]),
        d["O"],
        st.OPEN,
        d["C"],
        st.CLOSE,
        frame([0.0] * 6),
    )
    eq, taken = st.portfolio(tr, d["C"].to_numpy(), 0.01, slots=1)
    assert eq[-1] == pytest.approx(102 * 0.99 / (101 * 1.01))
    assert list(taken) == [0]


def test_after_tax_carries_losses():
    idx = pd.to_datetime(["2021-01-01", "2021-12-31", "2022-12-31"])
    eq = pd.Series([1.0, 0.5, 1.0], idx)  # 損失の後に同額の利益 → 税金なし
    assert st.after_tax(eq) == pytest.approx(0.0, abs=1e-9)


def test_next_open_uses_later_date():
    us = pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-03"])
    jp = pd.Series([10.0, 11.0, 12.0, 13.0], pd.bdate_range("2024-01-01", periods=4))
    buy = pd.Series([True, False, False], us)
    sell = pd.Series([False, True, False], us)
    r = st.next_open_trades(buy, sell, 10, jp).iloc[0]
    assert (r.entry, r.exit) == (11.0, 12.0)


def test_repeat_prob_and_cluster_t():
    assert st.repeat_prob(np.array([0.01]), ns=(5,), n_sim=10)[5] == 1.0
    assert st.repeat_prob(np.array([-0.01]), block=3, ns=(5,), n_sim=10)[5] == 0.0
    # 同じ月の中で完全に同じ動きをする取引は、数を増やしても t 値が大きくならない
    m = np.arange(12)
    r = np.where(m % 2, 0.02, -0.01)
    t1 = st.cluster_t(r, m)
    t2 = st.cluster_t(np.repeat(r, 50), np.repeat(m, 50))
    assert t2 == pytest.approx(t1)
