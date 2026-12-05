import numpy as np
import pandas as pd
import pytest

from auto_stock_trade.evaluation import (
    CLOSE,
    NISA_FRAME,
    OPEN,
    TAX,
    Panel,
    build_panel,
    grid_trades,
    hold_trades,
    index_candidates,
    make_broker,
    simulate_year,
)


def panel(closes: list[float], opens: list[float] | None = None, raw: float = 1.0) -> Panel:
    """1銘柄・平日だけの Panel（2024年）。"""
    idx = pd.bdate_range("2024-01-02", periods=len(closes))
    c = pd.DataFrame({"X": closes}, idx)
    o = pd.DataFrame({"X": opens or closes}, idx)
    return Panel(
        O=o,
        H=c,
        L=c,
        C=c,
        Oraw=o * raw,
        Craw=c * raw,
        V=c * 0 + 1e6,
        member=c.notna(),
        fx=pd.Series(1.0, idx),
        market="JP",
    )


def frame(p: Panel, sig_days: list[int], exit_days: list[int], max_days: int = 50):
    sig = p.C * 0 > 1
    ex = p.C * 0 > 1
    for t in sig_days:
        sig.iloc[t] = True
    for t in exit_days:
        ex.iloc[t] = True
    return hold_trades(p, sig, ex, max_days, p.C * 0)


def run(p, cands, brk, **kw):
    return simulate_year(cands, index_candidates(cands), p, brk, 2024, **kw)


def test_hold_trades_buys_next_open_and_sells_after_exit_signal():
    p = panel([100, 100, 101, 102, 103, 104], opens=[100, 99, 101, 102, 105, 104])
    tr = frame(p, [0], [3])
    assert len(tr) == 1
    r = tr.iloc[0]
    assert (r.et, r.ep, r.entry) == (1, OPEN, 99)  # 翌日の寄付き
    assert (r.xt, r.xp, r.exit) == (4, OPEN, 105)  # 出口の翌日の寄付き


def test_paypay_spread_both_ways():
    p = panel([100, 100, 110, 110], opens=[100, 100, 110, 110])
    cands = frame(p, [0], [1])  # 1日目の寄付きで買い、2日目の寄付きで売る
    res = run(p, cands, make_broker("PayPay", "JP"), slots=1)
    expected = 110 * 0.995 / (100 * 1.005) - 1
    assert res.trades["ret"].iloc[0] == pytest.approx(expected)
    assert res.equity.iloc[-1] == pytest.approx(30_000 * (1 + expected))


def test_sbi_whole_shares_leave_cash():
    p = panel([7_000, 7_000, 7_700, 7_700])
    cands = frame(p, [0], [1])
    res = run(p, cands, make_broker("SBI", "JP"), slots=1)
    assert res.trades["invest"].iloc[0] == pytest.approx(28_000)  # 4株しか買えない
    assert res.equity.iloc[-1] == pytest.approx(30_000 + 4 * 700)


def test_whole_shares_skip_when_one_share_is_too_expensive():
    p = panel([40_000, 40_000, 40_000, 40_000])
    cands = frame(p, [0], [1])
    res = run(p, cands, make_broker("SBI", "JP"), slots=1)
    assert res.trades.empty


def test_nisa_frame_overflow_is_taxed():
    # 1回目（150万円）は NISA、2回目は枠を超えるので特定口座で課税される
    p = panel([100, 100, 110, 110, 110, 121, 121])
    cands = frame(p, [0, 3], [1, 4])
    res = run(p, cands, make_broker("SBI", "JP"), slots=1, capital_jpy=1_500_000)
    tr = res.trades
    assert list(tr["nisa"]) == [True, False]
    gain2 = tr["pnl"].iloc[1]
    assert gain2 > 0
    assert tr["pnl_at"].iloc[1] == pytest.approx(gain2 * (1 - TAX))
    assert tr["pnl_at"].iloc[0] == pytest.approx(tr["pnl"].iloc[0])
    assert 1_500_000 < NISA_FRAME < 3_000_000
    final = 1_500_000 + tr["pnl"].sum() - TAX * gain2
    assert res.equity.iloc[-1] == pytest.approx(final)


def test_open_position_is_closed_at_year_end():
    p = panel([100, 100, 120])
    cands = frame(p, [0], [])
    res = run(p, cands, make_broker("SBI", "JP"), slots=1)
    assert len(res.trades) == 1
    assert res.trades["exit_date"].iloc[0] == p.dates[-1]


def test_overnight_grid_buys_close_and_sells_next_open():
    p = panel([100, 100, 100], opens=[100, 103, 100])
    mask = p.C * 0 == 0
    tr = grid_trades(p, mask, CLOSE, OPEN, 1, p.C * 0)
    assert list(tr["et"]) == [0, 1]
    assert tr.iloc[0]["exit"] == 103
    res = run(p, tr, make_broker("SBI", "JP"), slots=1, capital_jpy=10_000)
    assert res.trades["ret"].iloc[0] == pytest.approx(0.03)


def test_build_panel_raw_price_undoes_split():
    rows = []
    for i, d in enumerate(pd.bdate_range("2024-01-02", periods=4)):
        split = 2.0 if i == 2 else 0.0
        rows.append(("X", d, 50.0, 50.0, 50.0, 50.0, 50.0, 1e6, 0.0, split))
    px = pd.DataFrame(
        rows,
        columns=[
            "ticker",
            "date",
            "open",
            "high",
            "low",
            "close",
            "adj_close",
            "volume",
            "dividend",
            "split",
        ],
    )
    p = build_panel(px, None, None, "JP")
    # 分割（2:1）の前の実際の株価は 100
    assert list(p.Craw["X"]) == [100.0, 100.0, 50.0, 50.0]
    assert np.isclose(p.fx.iloc[0], 1.0)
