import numpy as np
import pandas as pd
import pytest

from auto_stock_trade.backtest import (
    MarketConfig,
    blend_equity,
    max_drawdown,
    run_backtest,
    summarize,
)
from auto_stock_trade.indicators import add_indicators, rsi, sma
from auto_stock_trade.strategies import (
    MomentumStrategy,
    Position,
    TrendETFStrategy,
    month_start_flags,
)


def test_sma_and_rsi():
    s = pd.Series([1.0, 2, 3, 4, 5])
    assert sma(s, 3).tolist()[2:] == [2.0, 3.0, 4.0]
    up = rsi(pd.Series(np.arange(1.0, 30.0)), 14)
    assert up.iloc[-1] == 100.0
    down = rsi(pd.Series(np.arange(30.0, 1.0, -1)), 14)
    assert down.iloc[-1] == pytest.approx(0.0)


def test_max_drawdown():
    eq = pd.Series([100, 120, 90, 130], index=pd.date_range("2026-01-01", periods=4))
    assert max_drawdown(eq) == pytest.approx(-0.25)


class AlwaysBuyOnDay:
    """指定した日に買い、N日後に売るだけのテスト用戦略。"""

    name = "test"

    def __init__(self, buy_date: str, hold: int):
        self.buy_date = pd.Timestamp(buy_date)
        self.hold = hold

    def entry_mask(self, df):
        return df["date"] == self.buy_date

    def entry_score(self, df):
        return pd.Series(0.0, index=df.index)

    def stop_price(self, row):
        return 0.0

    def exit_reason(self, row, pos: Position):
        return "時間切れ" if pos.days >= self.hold else None


def make_ind(closes, opens=None) -> pd.DataFrame:
    dates = pd.bdate_range("2026-01-05", periods=len(closes))
    closes = np.asarray(closes, dtype=float)
    opens = closes if opens is None else np.asarray(opens, dtype=float)
    df = pd.DataFrame(
        {
            "ticker": "X",
            "date": dates,
            "open": opens,
            "high": np.maximum(opens, closes),
            "low": np.minimum(opens, closes),
            "close": closes,
            "adj_close": closes,
            "volume": 1e6,
            "dividend": 0.0,
            "split": 0.0,
        }
    )
    return add_indicators(df)


CFG_JP = MarketConfig("JP", spread=0.005, exec_next_open=True, benchmark="X", min_turnover=0)
CFG_US = MarketConfig("US", spread=0.007, exec_next_open=False, benchmark="X", min_turnover=0)


def test_jp_executes_at_next_open_with_spread():
    closes = [100, 100, 100, 110, 110, 110]
    opens = [100, 100, 100, 105, 110, 120]
    ind = make_ind(closes, opens)
    res = run_backtest(
        ind,
        AlwaysBuyOnDay("2026-01-06", hold=1),
        CFG_JP,
        max_positions=1,
        min_rows=0,
        use_market_filter=False,
    )
    tr = res.trades.iloc[0]
    # 1/6 の終値で判定 → 1/7 の始値 100 で買い（+0.5%）
    # → 1/7 の終値で時間切れ → 1/8 の始値 105 で売り（−0.5%）
    assert tr["cost"] == pytest.approx(100 * 1.005)
    assert tr["exit_price"] == pytest.approx(105 * 0.995)
    assert tr["ret"] == pytest.approx(105 * 0.995 / (100 * 1.005) - 1)
    assert res.equity.iloc[-1] == pytest.approx(10_000 * (1 + tr["ret"]))


def test_us_executes_at_same_day_close():
    ind = make_ind([100, 100, 110, 120])
    res = run_backtest(
        ind,
        AlwaysBuyOnDay("2026-01-06", hold=1),
        CFG_US,
        max_positions=1,
        min_rows=0,
        use_market_filter=False,
    )
    tr = res.trades.iloc[0]
    assert tr["cost"] == pytest.approx(100 * 1.007)  # 1/6 の終値
    assert tr["exit_price"] == pytest.approx(110 * 0.993)  # 1/7 の終値
    s = summarize(res)
    assert s["取引数"] == 1 and s["勝率"] == 1.0


def make_multi(series: dict[str, np.ndarray]) -> pd.DataFrame:
    frames = []
    for t, closes in series.items():
        closes = np.asarray(closes, dtype=float)
        frames.append(
            pd.DataFrame(
                {
                    "ticker": t,
                    "date": pd.bdate_range("2026-01-05", periods=len(closes)),
                    "open": closes,
                    "high": closes,
                    "low": closes,
                    "close": closes,
                    "adj_close": closes,
                    "volume": 1e6,
                    "dividend": 0.0,
                    "split": 0.0,
                }
            )
        )
    return add_indicators(pd.concat(frames, ignore_index=True))


def test_month_start_flags():
    df = pd.DataFrame({"date": pd.to_datetime(["2026-01-30", "2026-02-02", "2026-02-03"])})
    assert month_start_flags(df).tolist() == [True, True, False]


def test_momentum_holds_strongest_and_rotates_monthly():
    n = 320
    days = np.arange(n)
    ind = make_multi(
        {
            "SLOW": 100 * 1.001**days,
            "FAST": 100 * 1.003**days,
            "DOWN": 100 * 0.999**days,
        }
    )
    res = run_backtest(
        ind,
        MomentumStrategy(mom_col="mom126"),
        CFG_US,
        max_positions=1,
        min_rows=0,
        use_market_filter=False,
    )
    tr = res.trades
    assert len(tr) == 1  # 順位が変わらないので入れ替えない
    assert tr.iloc[0]["ticker"] == "FAST"
    entry = pd.Timestamp(tr.iloc[0]["entry_date"])
    assert month_start_flags(ind)[ind["date"] == entry].all()


def test_trend_etf_enters_above_sma200_and_exits_below():
    closes = np.r_[np.linspace(100, 150, 260), np.linspace(150, 100, 60)]
    ind = make_ind(closes)
    res = run_backtest(
        ind,
        TrendETFStrategy(),
        CFG_US,
        max_positions=1,
        min_rows=0,
        use_market_filter=False,
    )
    tr = res.trades
    assert len(tr) == 1
    assert tr.iloc[0]["reason"] == "200日線を割った"
    assert pd.Timestamp(tr.iloc[0]["entry_date"]) == ind["date"].iloc[199]  # 200日線が出た日


def test_momentum_trail_stop_sells_before_month_start():
    days = np.arange(320)
    closes = 100 * 1.003**days
    closes[300:] = closes[299] * 0.7  # 300日目に30%下落
    ind = make_multi({"S": closes})
    res = run_backtest(
        ind,
        MomentumStrategy(mom_col="mom126", trail_stop=0.2),
        CFG_US,
        max_positions=1,
        min_rows=0,
        use_market_filter=False,
    )
    tr = res.trades.iloc[0]
    assert tr["reason"] == "高値から20%下落"
    assert pd.Timestamp(tr["exit_date"]) == ind.loc[ind["ticker"] == "S", "date"].iloc[300]


def test_momentum_regime_exit_sells_when_benchmark_breaks_sma200():
    days = np.arange(320)
    bench = np.r_[100 * 1.001 ** days[:280], np.linspace(100 * 1.001**279, 60, 40)]
    ind = make_multi({"X": bench, "S": 100 * 1.003**days})
    res = run_backtest(
        ind,
        MomentumStrategy(mom_col="mom126", regime_exit=True),
        CFG_US,
        max_positions=1,
        min_rows=0,
        use_market_filter=False,
    )
    tr = res.trades.iloc[0]
    assert tr["ticker"] == "S"
    assert tr["reason"] == "相場全体が200日線を割った"
    x = ind[ind["ticker"] == "X"]
    first_break = x.loc[x["close"] < x["sma200"], "date"].min()
    assert pd.Timestamp(tr["exit_date"]) == first_break


def test_blend_equity_rebalances_monthly_with_cost():
    idx = pd.to_datetime(["2026-01-29", "2026-01-30", "2026-02-02", "2026-02-03"])
    a = pd.Series([1.0, 2, 2, 2], index=idx)
    b = pd.Series([1.0, 1, 1, 1], index=idx)
    out = blend_equity({"a": a, "b": b}, {"a": 1, "b": 1}, cost=0.01)
    # 1/30: 0.5×2 + 0.5 = 1.5 → 2/2 に 0.75 ずつへ戻す（0.25 を動かす、往復1%×2）
    assert out.tolist() == pytest.approx([1.0, 1.5, 1.495, 1.495])


def test_raw_factor_restores_actual_price_before_split():
    df = make_ind([100, 100, 100, 100])[["ticker", "date", "open", "high", "low", "close"]]
    df = df.assign(adj_close=100.0, volume=1e6, dividend=0.0, split=[0.0, 0.0, 5.0, 0.0])
    # 分割の前日まで、実際の株価は 500 だった
    assert add_indicators(df)["raw_factor"].tolist() == [5.0, 5.0, 1.0, 1.0]


def test_whole_shares_buys_integer_lots_and_skips_unaffordable():
    ind = make_ind([3000, 3000, 3300, 3300])
    cfg = MarketConfig("JP", 0.0, False, "X", 0, whole_shares=True)
    kw = dict(max_positions=1, min_rows=0, min_order=0, use_market_filter=False)
    res = run_backtest(ind, AlwaysBuyOnDay("2026-01-06", hold=1), cfg, capital=10_000, **kw)
    # 10,000円で3,000円の株は3株。300円×3株の利益で、残り1,000円は現金のまま
    assert res.equity.iloc[-1] == pytest.approx(10_900)
    res = run_backtest(ind, AlwaysBuyOnDay("2026-01-06", hold=1), cfg, capital=2_000, **kw)
    assert len(res.trades) == 0


def test_whole_shares_uses_actual_price_and_fx():
    ind = make_ind([100, 100, 110, 110]).assign(raw_factor=10.0)  # 当時の実際の株価は1,000
    cfg = MarketConfig("US", 0.0, False, "X", 0, whole_shares=True, lot_fx=2.0)
    res = run_backtest(
        ind,
        AlwaysBuyOnDay("2026-01-06", hold=1),
        cfg,
        capital=5_000,
        max_positions=1,
        min_rows=0,
        min_order=0,
        use_market_filter=False,
    )
    # 1株 1,000×2 = 2,000。2株で 4,000、+10% で 400 の利益
    assert res.equity.iloc[-1] == pytest.approx(5_400)


def test_member_mask_limits_candidates_and_drops_sell_at_next_rebalance():
    days = np.arange(320)
    ind = make_multi({"SLOW": 100 * 1.001**days, "FAST": 100 * 1.003**days})
    # FAST は2027年2月以降、指数から外れたことにする
    member = (ind["ticker"] == "SLOW") | (ind["date"] < "2027-02-01")
    res = run_backtest(
        ind,
        MomentumStrategy(mom_col="mom126"),
        CFG_US,
        max_positions=1,
        min_rows=0,
        use_market_filter=False,
        member=member,
    )
    assert res.trades["ticker"].tolist() == ["FAST", "SLOW"]
    assert pd.Timestamp(res.trades.iloc[0]["exit_date"]) == pd.Timestamp("2027-02-01")


def test_stale_position_is_closed_at_last_price():
    days = np.arange(320)
    ind = make_multi({"SLOW": 100 * 1.001**days, "FAST": 100 * 1.003**days})
    ind = ind[~((ind["ticker"] == "FAST") & (ind["date"] > "2027-01-15"))].reset_index(drop=True)
    res = run_backtest(
        ind,
        MomentumStrategy(mom_col="mom126"),
        CFG_US,
        max_positions=1,
        min_rows=0,
        use_market_filter=False,
        stale_days=14,
    )
    tr = res.trades.iloc[0]
    assert tr["ticker"] == "FAST" and tr["reason"] == "株価が途絶えた"
    last = ind.loc[ind["ticker"] == "FAST", "close"].iloc[-1]
    assert tr["exit_price"] == pytest.approx(last * 0.993)


def test_month_start_flags_nth_day():
    df = pd.DataFrame({"date": pd.to_datetime(["2026-01-30", "2026-02-02", "2026-02-03"])})
    assert month_start_flags(df, nth=1).tolist() == [True, False, True]
