"""検証ループの実行（記録は experiments/log.md、前提と合格ラインは docs/research.md の 3・9 節）。

    uv run python scripts/experiments/strategy_loop.py L01            # ループ L01（2015〜2023年だけを使う）
    uv run python scripts/experiments/strategy_loop.py --board        # 全ループの一覧（results/board.md）
    uv run python scripts/experiments/strategy_loop.py --final L05    # 最終テスト（2024年〜）。最後に1回だけ

結果は experiments/results/<ID>.md と <ID>.json に書き出す。
最終テストの期間（2024年〜）は --final を付けたときしか計算しない。
"""

# ruff: noqa: E501, E741
from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from auto_stock_trade import DATA_DIR, PROJECT_ROOT, db
from auto_stock_trade.config import db_path
from auto_stock_trade.evaluation import (
    CLOSE,
    OPEN,
    TEST,
    TRADE_COLS,
    TRAIN,
    VALID,
    GridRun,
    Panel,
    benchmark_rets,
    build_panel,
    curve_stats,
    grid_trades,
    hold_trades,
    index_candidates,
    judge,
    make_broker,
    rsi,
    run_grid,
    select,
    simulate_year,
    sma,
    walk_forward,
)
from auto_stock_trade.index_members import membership_mask
from auto_stock_trade.quality import check_prices

LONG_DB = db_path().parent / "research_long.db"
MEMBERS_LONG = DATA_DIR / "index_members_long.csv"
OUT = PROJECT_ROOT / "experiments" / "results"
BENCH = {"JP": "1348.T", "US": "SPY"}  # TOPIX 連動 ETF（1306.T は古いデータが壊れている）と SPY
INDEX = {"JP": "N225", "US": "SP500"}
REUSED = {"PARA"}  # 同じティッカーが別の会社に使い回された銘柄
BROKERS = ["PayPay", "SBI"]
UNIVERSE_NAMES = {
    "JP_stocks": "日本株（当時の日経225）",
    "US_stocks": "米国株（当時のS&P500）",
    "JP_etf": "日本 ETF（TOPIX: 1348.T）",
    "US_etf": "米国 ETF（SPY）",
    "US_spym": "米国 ETF（SPYM・1株単位）",
    "JP_sp500": "東証の S&P500 ETF（1547.T・1株単位）",
}
# 指数 ETF の対象: (市場, ティッカー, ETF として扱うか)。ETF として扱う場合、SBI は「東証の安い ETF で
# 代用し、端数も買える・滑り0.05%」とみなす（make_broker の etf=True）。扱わない場合は、その銘柄を
# 1株単位（SBI）・金額指定（PayPay）で実際に売買する前提で計算する。ベンチマークはその銘柄自身
ETF_UNIVERSES = {
    "JP_etf": ("JP", "1348.T", True),
    "US_etf": ("US", "SPY", True),
    "US_spym": ("US", "SPYM", False),
    "JP_sp500": ("JP", "1547.T", False),
}


# ---------------------------------------------------------------- 対象銘柄


@dataclass
class Universe:
    key: str
    market: str
    etf: bool
    panel: Panel
    bench_close: pd.Series
    bench_open: pd.Series
    slots: int
    cache: dict = field(default_factory=dict)

    def ind(self, name: str, fn: Callable[[], pd.DataFrame]) -> pd.DataFrame:
        if name not in self.cache:
            self.cache[name] = fn()
        return self.cache[name]


_UNIVERSES: dict[str, Universe] = {}


def universe(key: str) -> Universe:
    if key in _UNIVERSES:
        return _UNIVERSES[key]
    if key in ETF_UNIVERSES:
        market, ticker, as_etf = ETF_UNIVERSES[key]
    else:
        market, ticker, as_etf = key.split("_")[0], BENCH[key.split("_")[0]], False
    conn = db.connect(LONG_DB)
    fx = None
    if market == "US":
        fx = db.load_prices(conn, ["JPY=X"]).set_index("date")["close"]
    bench = db.load_prices(conn, [ticker])
    if key not in ETF_UNIVERSES:
        mem = pd.read_csv(MEMBERS_LONG, dtype=str)
        names = sorted(set(mem.loc[mem["index"] == INDEX[market], "yf_ticker"]) - REUSED)
        px = db.load_prices(conn, names)
        issues = check_prices(px, dict.fromkeys(px["ticker"].unique(), market))
        bad = issues[(issues["severity"] == "error") & (issues["check_name"] != "stale")]
        px = px[~px["ticker"].isin(set(bad["ticker"]))].reset_index(drop=True)
        member = membership_mask(px, mem, INDEX[market])
        slots = 3
    else:
        px, member, slots = bench.copy(), None, 1
    conn.close()
    p = build_panel(px, member, fx, market)
    # 出来高のない日（売買できない日）は対象外。200日分の履歴がそろってから使う
    p.member &= (p.V > 0) & (p.C.notna().cumsum() >= 200)
    f = bench["adj_close"] / bench["close"]
    b = bench.assign(o=bench["open"] * f).set_index("date")
    u = Universe(key, market, as_etf, p, b["adj_close"], b["o"], slots)
    _UNIVERSES[key] = u
    return u


# ---------------------------------------------------------------- 戦略


@dataclass
class Strategy:
    name: str
    hypothesis: str
    grid: list[dict]
    make: Callable[[Universe, dict], pd.DataFrame]
    universes: list[str]
    brokers: list[str] = field(default_factory=lambda: list(BROKERS))


def rsi_ind(u: Universe, n: int) -> pd.DataFrame:
    return u.ind(f"rsi{n}", lambda: rsi(u.panel.C, n))


def ma(u: Universe, n: int) -> pd.DataFrame:
    return u.ind(f"sma{n}", lambda: sma(u.panel.C, n))


def rsi_grid() -> list[dict]:
    g = [{"n": 2, "buy": b, "sell": s, "days": 10} for b in (5, 10, 20) for s in (50, 70, 90)]
    g += [
        {"n": 14, "buy": b, "sell": s, "days": 40} for b in (20, 25, 30, 35) for s in (50, 60, 70)
    ]
    return g


def make_rsi(trend: bool) -> Callable[[Universe, dict], pd.DataFrame]:
    def make(u: Universe, q: dict) -> pd.DataFrame:
        r = rsi_ind(u, q["n"])
        sig = r < q["buy"]
        if trend:
            sig &= ma(u, 200) < u.panel.C
        return hold_trades(u.panel, sig, r > q["sell"], q["days"], r)

    return make


def market_ok(u: Universe) -> pd.Series:
    """基準 ETF（1348.T・SPY）の終値が200日線より上か（日付ごと）。"""

    def calc() -> pd.Series:
        b = u.bench_close.reindex(u.panel.dates).ffill()
        return b > b.rolling(200, min_periods=200).mean()

    return u.ind("market_ok", calc)


def wide(u: Universe, s: pd.Series) -> pd.DataFrame:
    """日付ごとの値を、全銘柄に広げた表にする。"""
    return pd.DataFrame(
        np.repeat(s.to_numpy()[:, None], u.panel.C.shape[1], axis=1),
        index=u.panel.C.index,
        columns=u.panel.C.columns,
    )


def make_overnight(u: Universe, q: dict) -> pd.DataFrame:
    """大引けで買い、翌営業日の寄付きで売る（SBI の S株なら、13:30 までの注文で大引けに約定する）。

    大引けの注文は 13:30 までに出すので、判定には前日の終値までの情報だけを使う。
    """
    C = u.panel.C
    mask = C.notna()
    if q["filter"] == "trend":  # 前日の終値が200日線より上の銘柄だけ
        mask &= (ma(u, 200) < C).shift(1, fill_value=False)
    elif q["filter"] == "market":  # 前日に基準 ETF が200日線より上のときだけ
        mask &= wide(u, market_ok(u).shift(1, fill_value=False))
    r5 = (C / C.shift(5) - 1).shift(1)  # 前日までの5日間の上昇率
    rng = np.random.default_rng(0)
    prio = {
        "rev": r5,  # 下がった銘柄から
        "mom": -r5,  # 上がった銘柄から
        "rand": pd.DataFrame(rng.random(C.shape), C.index, C.columns),
    }[q["prio"]]
    return grid_trades(u.panel, mask, CLOSE, OPEN, 1, prio)


def make_tom(u: Universe, q: dict) -> pd.DataFrame:
    """月末月初: 月末から数えて k 日目の寄付きで買い、翌月の m 日目の寄付きで売る（日付は事前に決まる）。"""
    p = u.panel
    d = p.dates
    month = pd.Series(d.to_period("M"), index=d)
    pos = month.groupby(month).cumcount().to_numpy()  # 月の何日目か（0始まり）
    size = month.groupby(month).transform("size").to_numpy()
    O, Oraw = p.O.to_numpy()[:, 0], p.Oraw.to_numpy()[:, 0]
    M = p.member.to_numpy()[:, 0]
    entries = np.flatnonzero(size - pos == q["k"])
    rows = []
    for e in entries:
        nxt = np.flatnonzero((month.to_numpy() == month.iloc[e] + 1) & (pos == q["m"] - 1))
        if not len(nxt) or not M[e] or not np.isfinite(O[e]) or not np.isfinite(O[nxt[0]]):
            continue
        x = int(nxt[0])
        rows.append((0, e, OPEN, O[e], Oraw[e], x, OPEN, O[x], 0.0))
    return pd.DataFrame(rows, columns=TRADE_COLS)


def make_breakout(u: Universe, q: dict) -> pd.DataFrame:
    """直近 n 日の高値を、出来高を伴って上抜けたら買う（200日線より上のみ）。x 日安値を割ったら売る。"""
    p = u.panel
    hh = u.ind(f"hh{q['n']}", lambda: p.H.rolling(q["n"]).max().shift(1))
    ll = u.ind(f"ll{q['x']}", lambda: p.L.rolling(q["x"]).min().shift(1))
    volr = u.ind("volr", lambda: p.V / p.V.rolling(20).mean().shift(1))
    sig = (hh < p.C) & (ma(u, 200) < p.C) & (volr > q["v"])
    exit_sig = ll > p.C
    if q.get("market"):  # L11: 基準 ETF が200日線より上のときだけ買い、割ったら手放す
        ok = wide(u, market_ok(u))
        sig &= ok
        exit_sig |= ~ok
    return hold_trades(p, sig, exit_sig, 60, -volr)


def make_tom_rsi(u: Universe, q: dict) -> pd.DataFrame:
    """月末月初（L04）と RSI(2) の押し目買い（L01）を、同じ ETF で両方使う。どちらかで持っている
    間は、もう一方の買いは見送る（資金は1つ）。月末月初を優先する。"""
    tom = make_tom(u, {"k": q["k"], "m": q["m"]})
    r = rsi_ind(u, 2)
    dip = hold_trades(u.panel, r < q["buy"], r > q["sell"], 10, r)
    dip["prio"] = 1.0 + dip["prio"]  # 同じ日なら月末月初（prio=0）を先に
    return pd.concat([tom, dip], ignore_index=True)


def last_day(u: Universe, freq: str) -> pd.DataFrame:
    """月（freq="M"）や週（"W-FRI"）の最後の営業日なら真（全銘柄に広げた表）。"""

    def calc() -> pd.DataFrame:
        per = pd.Series(u.panel.dates.to_period(freq), index=u.panel.dates)
        return wide(u, per != per.shift(-1))

    return u.ind(f"last_{freq}", calc)


def make_rsi_market(u: Universe, q: dict) -> pd.DataFrame:
    """L02 に「基準 ETF が200日線より上のときだけ買う」を加え、相場全体の下げでは買わない。"""
    r = rsi_ind(u, q["n"])
    ok = wide(u, market_ok(u))
    sig = (r < q["buy"]) & (ma(u, 200) < u.panel.C) & ok
    exit_sig = r > q["sell"]
    if q.get("mexit"):
        exit_sig |= ~ok  # 相場全体が200日線を割ったら手放す
    return hold_trades(u.panel, sig, exit_sig, q["days"], r)


def make_momentum(u: Universe, q: dict) -> pd.DataFrame:
    """月末に、過去 look 日（直近1か月を除く）の上昇率が上位の銘柄を買う。順位が keep 位より
    下がったら、次の月末に手放す。"""
    p = u.panel
    C = p.C
    mom = u.ind(f"mom{q['look']}", lambda: C.shift(21) / C.shift(q["look"]) - 1)
    m = mom.where(p.member)
    rank = u.ind(f"rank{q['look']}", lambda: m.rank(axis=1, ascending=False))
    me = last_day(u, "M")
    sig = me & (rank <= 3)
    exit_sig = me & ~(rank <= q["keep"])
    if q["market"]:
        ok = wide(u, market_ok(u))
        sig &= ok
        exit_sig |= me & ~ok
    return hold_trades(p, sig, exit_sig, 260, -m)


def make_reversal(u: Universe, q: dict) -> pd.DataFrame:
    """週の最後の営業日に、直近 look 日でいちばん下がった銘柄を買い、hold 日後に売る。"""
    p = u.panel
    C = p.C
    r = u.ind(f"ret{q['look']}", lambda: C / C.shift(q["look"]) - 1)
    sig = last_day(u, "W-FRI") & r.notna() & p.member
    if q["trend"]:
        sig &= ma(u, 200) < C
    # 同時に持つのは3銘柄なので、候補は下落率の大きい10銘柄までに絞る（計算を速くするため）
    sig &= r.where(sig).rank(axis=1) <= 10
    return hold_trades(p, sig, pd.DataFrame(False, C.index, C.columns), q["hold"], r)


def make_ibs(u: Universe, q: dict) -> pd.DataFrame:
    """IBS（安値に近い引け）が低い日に買い、高くなったら売る。"""
    p = u.panel
    ibs = u.ind("ibs", lambda: ((p.C - p.L) / (p.H - p.L)).where(p.H > p.L))
    sig = ibs < q["buy"]
    if q["trend"]:
        sig &= ma(u, 200) < p.C
    return hold_trades(p, sig, ibs > q["sell"], 10, ibs)


ALL = ["JP_stocks", "US_stocks", "JP_etf", "US_etf"]
ETFS = ["JP_etf", "US_etf"]
STOCKS = ["JP_stocks", "US_stocks"]

STRATEGIES: dict[str, Strategy] = {
    "L01": Strategy(
        "RSI 逆張り（単体）",
        "短期の売られすぎ（RSI が低い）は戻りやすい。RSI が買いのしきい値を下回ったら翌朝買い、"
        "売りのしきい値を上回ったら翌朝売る",
        rsi_grid(),
        make_rsi(trend=False),
        ALL,
    ),
    "L02": Strategy(
        "RSI 逆張り＋200日線",
        "L01 に「終値が200日線より上のときだけ買う」を加える。上昇トレンド中の一時的な下げだけを"
        "狙えば、下げ続ける銘柄をつかみにくくなる",
        rsi_grid(),
        make_rsi(trend=True),
        ALL,
    ),
    "L03": Strategy(
        "夜だけ持つ（大引けで買い、翌朝の寄付きで売る）",
        "株のリターンの多くは取引時間外（夜間）に生まれ、日中はほぼ0という研究がある。SBI の S株なら"
        "大引けと寄付きで手数料0円で売買できるので、夜間の分だけを取れるかもしれない",
        [
            {"filter": f, "prio": r}
            for f in ("none", "trend", "market")
            for r in ("rev", "mom", "rand")
        ],
        make_overnight,
        ["JP_stocks", "JP_etf"],
    ),
    "L04": Strategy(
        "月末月初（ターン・オブ・ザ・マンス）",
        "給料・年金・投信の資金が月末月初に入るため、その数日は指数が上がりやすい。月末の k 日前の"
        "寄付きで指数 ETF を買い、翌月 m 日目の寄付きで売る",
        [{"k": k, "m": m} for k in (1, 2, 3, 4, 5) for m in (1, 2, 3, 4, 5)],
        make_tom,
        ETFS,
    ),
    "L05": Strategy(
        "ブレイクアウト（高値更新＋出来高）",
        "直近の高値を出来高を伴って上抜けた銘柄は、その後も上がりやすい（52週高値の研究、前回の"
        "S6 はコスト前で1回+1.5%）。1回の値幅が大きいので PayPay のコストにも耐えうる",
        [{"n": n, "x": x, "v": v} for n in (20, 55) for x in (10, 20) for v in (1.0, 1.5)],
        make_breakout,
        STOCKS,
    ),
    "L06": Strategy(
        "IBS 逆張り（指数 ETF）",
        "その日の安値近くで引けた（IBS が低い）指数 ETF は、翌日以降に戻りやすい",
        [
            {"buy": b, "sell": s, "trend": t}
            for b in (0.1, 0.2, 0.3)
            for s in (0.6, 0.8)
            for t in (0, 1)
        ],
        make_ibs,
        ETFS,
    ),
    "L07": Strategy(
        "RSI 逆張り＋200日線＋相場全体の条件",
        "L02 の個別株は、2018年末・2020年3月のような相場全体の下げで最大DD が20%を超えた。"
        "基準 ETF（1348.T・SPY）が200日線より上のときだけ買えば、全体の下げでの連敗を避けられる",
        [{**g, "mexit": x} for g in rsi_grid() for x in (0, 1)],
        make_rsi_market,
        STOCKS,
    ),
    "L08": Strategy(
        "モメンタム・ローテーション（月1回）",
        "過去半年〜1年でよく上がった銘柄は、その後もしばらく上がりやすい。月末に上位3銘柄を買い、"
        "順位が下がったら入れ替える",
        [
            {"look": lk, "keep": k, "market": m}
            for lk in (126, 252)
            for k in (5, 20)
            for m in (0, 1)
        ],
        make_momentum,
        STOCKS,
    ),
    "L09": Strategy(
        "短期リバーサル（週1回）",
        "直近1〜2週間で大きく下がった大型株は、翌週に戻りやすい（売りの行き過ぎ）",
        [{"look": lk, "hold": h, "trend": t} for lk in (5, 10) for h in (5, 10) for t in (0, 1)],
        make_reversal,
        STOCKS,
    ),
    "L10": Strategy(
        "月末月初（持つ期間を広げ、1株単位の ETF でも確かめる）",
        "L04 で選ばれた k=5・m=5 は試した範囲の端だった。k・m を1〜8に広げる。あわせて、3万円で"
        "実際に買える S&P500 ETF（SPYM を SBI の NISA で1株単位、東証の 1547.T を1株単位）でも試す",
        [{"k": k, "m": m} for k in range(1, 9) for m in range(1, 9)],
        make_tom,
        ["US_etf", "US_spym", "JP_sp500"],
    ),
    "L11": Strategy(
        "ブレイクアウト＋相場全体の条件",
        "L05 の最大DD（学習期間 -35%）は、相場全体の下げでの損切りの遅れが原因。基準 ETF が200日線より"
        "上のときだけ買い、割ったらすぐ手放す",
        [
            {"n": n, "x": x, "v": v, "market": 1}
            for n in (20, 55)
            for x in (10, 20)
            for v in (1.0, 1.5)
        ],
        make_breakout,
        STOCKS,
    ),
    "L12": Strategy(
        "月末月初＋RSI(2) の押し目買い（S&P500 ETF）",
        "月末月初（L04）は月1回で t 値が足りない。同じ S&P500 ETF で、L01 で SBI ならプラスだった"
        "RSI(2) の押し目買いも使えば、回数が増えて偶然と区別しやすくなる",
        [
            {"k": k, "m": m, "buy": b, "sell": s}
            for k in (3, 5, 7)
            for m in (3, 5, 7)
            for b in (5, 10)
            for s in (70, 90)
        ],
        make_tom_rsi,
        ["US_etf", "US_spym", "JP_sp500"],
    ),
}


# ---------------------------------------------------------------- 評価


def neighbors(grid: list[dict], best: dict) -> list[dict]:
    """1つの値だけを、隣の値にずらした設定。"""
    out = []
    for k, v in best.items():
        same = [g for g in grid if all(g[x] == best[x] for x in best if x != k)]
        vals = sorted({g[k] for g in same})
        if len(vals) < 2 or not isinstance(v, int | float):
            continue
        i = vals.index(v)
        for jj in (i - 1, i + 1):
            if 0 <= jj < len(vals):
                out.append(next(g for g in same if g[k] == vals[jj]))
    return out


def bench_stats(u: Universe, brk_name: str, years: list[int], exposure: float) -> tuple[dict, dict]:
    """(そのままの ETF, 投資比率をそろえた ETF) の成績。"""
    brk = make_broker(brk_name, u.market, etf=True)
    start, end = f"{years[0]}-01-01", f"{years[-1]}-12-31"
    fx = float(u.panel.fx[u.panel.fx.index >= start].iloc[0])
    r = benchmark_rets(u.bench_close, u.bench_open, start, end, brk.one_way(True, fx))
    return curve_stats(r), curve_stats(r * exposure)


def evaluate(sid: str, strat: Strategy, ukey: str, brk_name: str) -> dict:
    u = universe(ukey)
    brk = make_broker(brk_name, u.market, etf=u.etf)
    years = TRAIN + VALID
    runs = run_grid(lambda q: strat.make(u, q), strat.grid, u.panel, brk, years, slots=u.slots)
    best = select(runs, TRAIN)
    tr_s, va_s = best.stats(TRAIN), best.stats(VALID)
    wf = walk_forward(runs)
    bm_tr, _ = bench_stats(u, brk_name, TRAIN, tr_s["投資比率"])
    bm_va, rm_va = bench_stats(u, brk_name, VALID, va_s["投資比率"])
    # 頑健性: コストを片道 +0.1%、パラメータを1段ずらす
    brk2 = make_broker(brk_name, u.market, etf=u.etf, extra_slip=0.001)
    rc = run_grid(lambda q: strat.make(u, q), [best.params], u.panel, brk2, VALID, slots=u.slots)
    rc_s = rc[0].stats(VALID)
    nb = neighbors(strat.grid, best.params)
    nb_s = [next(r for r in runs if r.params == q).stats(VALID) for q in nb]
    marks = judge(tr_s, va_s, wf, rm_va, rc_s, nb_s)
    return {
        "loop": sid,
        "strategy": strat.name,
        "universe": ukey,
        "broker": brk_name,
        "params": best.params,
        "train": tr_s,
        "valid": va_s,
        "wf": {k: v for k, v in wf.items() if k != "選ばれた設定"},
        "wf_picks": [(y, q) for y, q in wf["選ばれた設定"]],
        "bench_train": bm_tr,
        "bench_valid": bm_va,
        "riskmatched_valid": rm_va,
        "robust_cost": rc_s,
        "robust_neighbors": [{"params": q, **s} for q, s in zip(nb, nb_s, strict=True)],
        "judge": marks,
        "pass": all(marks.values()),
        "yearly": {y: curve_stats(best.period([y])[0])["年率"] for y in years},
        "all_params_valid": [
            {
                "params": r.params,
                **{k: r.stats(VALID)[k] for k in ("年率", "最大DD", "期待値", "取引数")},
            }
            for r in runs
        ],
    }


# ---------------------------------------------------------------- 出力


def pct(v, n: int = 1) -> str:
    return "-" if v is None or not np.isfinite(v) else f"{v:+.{n}%}"


def num(v, n: int = 2) -> str:
    return "-" if v is None or not np.isfinite(v) else f"{v:.{n}f}"


def fmt_params(q: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in q.items())


def report(sid: str, strat: Strategy, rows: list[dict], secs: float) -> str:
    L = [
        f"# {sid} {strat.name}",
        "",
        f"- 実行日: {date.today()}（{secs:.0f}秒）。再現: `uv run python scripts/experiments/strategy_loop.py {sid}`",
        f"- 仮説: {strat.hypothesis}",
        "- 期間: 学習 2015〜2021、検証 2022〜2023（最終テスト 2024年〜は使っていない）。資金3万円、毎年1月に3万円に戻す",
        "- 設定の選び方: 学習期間で最大DD 20%以内・取引が年5回以上のうち、シャープレシオが最大",
        "",
        "## 判定",
        "",
        "| 対象 | 証券会社 | 設定 | 合否 | 満たさなかった項目 |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        ng = [k for k, v in r["judge"].items() if not v]
        L.append(
            f"| {UNIVERSE_NAMES[r['universe']]} | {r['broker']} | {fmt_params(r['params'])} | "
            f"{'合格' if r['pass'] else '不合格'} | {', '.join(ng) or '-'} |"
        )
    L += [
        "",
        "## 成績（検証期間 2022〜2023）",
        "",
        "| 対象 | 証券 | 年率 | 最大DD | シャープ | 期待値/回 | t値(WF) | PF | 回数 | 勝率 | 投資比率 | ETF 年率/DD | リスク同等ETF 年率 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        v, wf, b, rm = r["valid"], r["wf"], r["bench_valid"], r["riskmatched_valid"]
        L.append(
            f"| {UNIVERSE_NAMES[r['universe']]} | {r['broker']} | {pct(v['年率'])} | {pct(v['最大DD'])} | "
            f"{num(v['シャープ'])} | {pct(v['期待値'], 2)} | {num(wf['t値'], 1)} | {num(v['PF'])} | "
            f"{v['取引数']} | {pct(v['勝率'], 0)} | {pct(v['投資比率'], 0)} | "
            f"{pct(b['年率'])} / {pct(b['最大DD'])} | {pct(rm['年率'])} |"
        )
    L += [
        "",
        "## 学習期間（2015〜2021）とウォークフォワード（2018〜2023の各年）",
        "",
        "| 対象 | 証券 | 学習 年率 | 学習 最大DD | 学習 期待値 | 学習 回数 | ETF 年率/DD | WF 年率 | WF プラスの年 | WF 効率 | コスト+0.1% 期待値 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        t, wf, b = r["train"], r["wf"], r["bench_train"]
        L.append(
            f"| {UNIVERSE_NAMES[r['universe']]} | {r['broker']} | {pct(t['年率'])} | {pct(t['最大DD'])} | "
            f"{pct(t['期待値'], 2)} | {t['取引数']} | {pct(b['年率'])} / {pct(b['最大DD'])} | "
            f"{pct(wf['年率'])} | {wf['プラスの年']}/6 | {num(wf['効率'])} | {pct(r['robust_cost']['期待値'], 2)} |"
        )
    L += ["", "## 年ごとの年率（選んだ設定）", ""]
    yrs = TRAIN + VALID
    L.append("| 対象 | 証券 | " + " | ".join(map(str, yrs)) + " |")
    L.append("|---|---|" + "---|" * len(yrs))
    for r in rows:
        L.append(
            f"| {UNIVERSE_NAMES[r['universe']]} | {r['broker']} | "
            + " | ".join(pct(r["yearly"].get(y)) for y in yrs)
            + " |"
        )
    L += ["", "## ウォークフォワードで選ばれた設定", ""]
    for r in rows:
        picks = ", ".join(f"{y}: {fmt_params(q)}" for y, q in r["wf_picks"])
        L.append(f"- {UNIVERSE_NAMES[r['universe']]} / {r['broker']}: {picks}")
    return "\n".join(L) + "\n"


def to_json(o):
    if isinstance(o, dict):
        return {str(k): to_json(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [to_json(v) for v in o]
    if isinstance(o, np.integer | np.bool_):
        return o.item()
    if isinstance(o, float | np.floating):
        return None if not np.isfinite(o) else float(o)
    return o


def run_loop(sid: str) -> None:
    strat = STRATEGIES[sid]
    t0 = time.time()
    rows = []
    for ukey in strat.universes:
        for b in strat.brokers:
            print(f"{sid} {ukey} {b} ...", flush=True)
            rows.append(evaluate(sid, strat, ukey, b))
    OUT.mkdir(parents=True, exist_ok=True)
    md = report(sid, strat, rows, time.time() - t0)
    (OUT / f"{sid}.md").write_text(md, encoding="utf-8")
    (OUT / f"{sid}.json").write_text(
        json.dumps(to_json(rows), ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(md)


# ---------------------------------------------------------------- 最終テスト


def final_test(ids: list[str]) -> None:
    """選んだ設定を固定したまま、2024年〜で1回だけ試す。

    ids は "L04"（そのループの全部）か "L04:US_etf:SBI"（対象と証券会社を指定）。
    """
    rows = []
    for spec in ids:
        sid, *only = spec.split(":")
        strat = STRATEGIES[sid]
        for r in json.loads((OUT / f"{sid}.json").read_text(encoding="utf-8")):
            if only and [r["universe"], r["broker"]] != only:
                continue
            u = universe(r["universe"])
            brk = make_broker(r["broker"], u.market, etf=u.etf)
            cands = strat.make(u, r["params"]).reset_index(drop=True)
            cidx = index_candidates(cands)
            run = GridRun(r["params"])
            for y in TEST:
                res = simulate_year(cands, cidx, u.panel, brk, y, slots=u.slots)
                if res is not None:
                    run.years[y] = res
            s = run.stats(TEST)
            bm, rm = bench_stats(u, r["broker"], TEST, s["投資比率"])
            ok = {
                "期待値>0": bool(np.isfinite(s["期待値"]) and s["期待値"] > 0),
                "年率>0": s["年率"] > 0,
                "リスク同等ETF以上": s["年率"] >= rm["年率"],
                "最大DD≤20%": s["最大DD"] >= -0.20,
                "シャープ≥0.5": s["シャープ"] >= 0.5,
                "PF≥1.2": bool(np.isfinite(s["PF"]) and s["PF"] >= 1.2),
                "取引≥20": s["取引数"] >= 20,
            }
            rows.append(
                {
                    **r,
                    "test": s,
                    "bench_test": bm,
                    "riskmatched_test": rm,
                    "test_judge": ok,
                    "test_pass": all(ok.values()),
                }
            )
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "final_test.json").write_text(
        json.dumps(to_json(rows), ensure_ascii=False, indent=1), encoding="utf-8"
    )
    L = [
        "# 最終テスト（2024-01〜直近）",
        "",
        f"- 実行日: {date.today()}。対象: {', '.join(ids)}",
        "",
        "| ループ | 対象 | 証券 | 設定 | 年率 | 最大DD | シャープ | 期待値/回 | PF | 回数 | ETF 年率/DD | リスク同等ETF | 合否 | 満たさなかった項目 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        s, b, rm = r["test"], r["bench_test"], r["riskmatched_test"]
        ng = [k for k, v in r["test_judge"].items() if not v]
        L.append(
            f"| {r['loop']} | {UNIVERSE_NAMES[r['universe']]} | {r['broker']} | {fmt_params(r['params'])} | "
            f"{pct(s['年率'])} | {pct(s['最大DD'])} | {num(s['シャープ'])} | {pct(s['期待値'], 2)} | "
            f"{num(s['PF'])} | {s['取引数']} | {pct(b['年率'])} / {pct(b['最大DD'])} | {pct(rm['年率'])} | "
            f"{'合格' if r['test_pass'] else '不合格'} | {', '.join(ng) or '-'} |"
        )
    md = "\n".join(L) + "\n"
    (OUT / "final_test.md").write_text(md, encoding="utf-8")
    print(md)


def board() -> None:
    """全ループの結果を1つの表にまとめる（experiments/results/board.md）。

    「改善」の目安は、満たした合格項目の数（12項目）。同じ数なら検証期間のシャープレシオ。
    """
    L = [
        "# 全ループの一覧（検証期間 2022〜2023）",
        "",
        "| ループ | 戦略 | 対象 | 証券 | 満たした項目 | 年率 | 最大DD（学習/検証） | シャープ | 期待値/回 | PF | 回数 | リスク同等ETF | WF t値 | WF プラスの年 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    best = None
    for f in sorted(OUT.glob("L*.json")):
        for r in json.loads(f.read_text(encoding="utf-8")):
            v, t, wf = r["valid"], r["train"], r["wf"]
            k = sum(r["judge"].values())
            key = (k, v["シャープ"] or -9)
            if best is None or key > best[0]:
                best = (key, r["loop"], r["universe"], r["broker"])
            L.append(
                f"| {r['loop']} | {r['strategy']} | {UNIVERSE_NAMES[r['universe']]} | {r['broker']} | "
                f"{k}/{len(r['judge'])} | {pct(v['年率'])} | {pct(t['最大DD'])} / {pct(v['最大DD'])} | "
                f"{num(v['シャープ'])} | {pct(v['期待値'], 2)} | {num(v['PF'])} | {v['取引数']} | "
                f"{pct(r['riskmatched_valid']['年率'])} | {num(wf['t値'], 1)} | {wf['プラスの年']}/6 |"
            )
    if best:
        L += [
            "",
            f"いちばん多く満たしたもの: {best[1]} {UNIVERSE_NAMES[best[2]]} / {best[3]}（{best[0][0]}項目）",
        ]
    md = "\n".join(L) + "\n"
    (OUT / "board.md").write_text(md, encoding="utf-8")
    print(md)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--final", action="store_true", help="最終テスト（2024年〜）を実行する")
    ap.add_argument("--board", action="store_true", help="全ループの一覧を作る")
    a = ap.parse_args()
    if a.board:
        board()
    elif a.final:
        final_test(a.ids)
    else:
        for sid in a.ids:
            run_loop(sid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
