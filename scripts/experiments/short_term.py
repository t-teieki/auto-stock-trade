"""スイング・デイトレードの代表的な戦術を、当時の指数採用銘柄で横並びに検証する（D-32）。

    uv run python scripts/experiments/short_term.py

問い: 「一時的に負けても、繰り返すうちに少額でも勝ちに転じる」戦術はあるか。

合格基準（結果を見る前に決めた。2026-11-30）。コストは D-29（日本株 片道0.1%、米国株 片道0.92%）:
 レベル1（繰り返せば勝ちに転じる）: 次の3つをすべて満たす
   1a. コスト後の1回平均が、学習（〜2022）・検証（2023〜）の両方でプラス
   1b. コスト後の1回平均の t 値（月単位でまとめて計算）が全期間で 3 以上
       （戦術を10個以上試すので、ふつうの 2 では偶然の当たりを拾う）
   1c. 5銘柄に分けて運用した税引後の年率が、学習・検証の両方でプラス
 レベル2（やる価値がある）: 1c の年率が、学習・検証の両方で基準 ETF の保有（税引後）を上回る
参考として、片道 0%・0.05%（API 対応の証券会社と寄付・引けの注文を想定）・0.5% でも計算する。

パラメータは教科書的な値のまま（調整しない）。判定は終値、約定は原則として次の営業日の始値。
デイトレードは日足から再現できるもの（寄付の指値、逆指値、引け成行）だけを扱う。
日中の値動きの順番が分からないため、日中の損切りは入れていない。
1株（または1口）未満でも買える前提で、最低注文金額・空売り・信用取引は考えない。
"""

# ruff: noqa: E741, SIM300
from __future__ import annotations

import sys
from datetime import date

import numpy as np
import pandas as pd

from auto_stock_trade import PROJECT_ROOT, db
from auto_stock_trade.cleaning import clean_prices
from auto_stock_trade.config import db_path
from auto_stock_trade.index_members import load_members, membership_mask
from auto_stock_trade.quality import check_prices
from auto_stock_trade.sources import YFinanceSource

END = "2026-11-27"
SPLIT = pd.Timestamp("2023-01-01")
TAX = 0.20315
COST = {"JP": 0.001, "US": 0.007 + 0.35 / 159.4}
COST_GRID = [0.0, 0.0005, 0.001, 0.005]
INDEX = {"JP": "N225", "US": "SP500"}
BENCH = {"JP": "1321.T", "US": "SPY"}
REUSED = {"PARA"}
SLOTS = 5
INDEX_DB = db_path().parent / "indices.db"
# 1321.T・1306.T は、Yahoo の2016年以前の株価が壊れていて補正しきれないため使わない
INDEX_TICKERS = ["SPY", "QQQ", "IWM", "EWJ", "^N225"]
TOKYO_SP500 = ["1547.T", "1655.T", "2558.T"]  # 東証に上場している S&P500 の ETF（円建て）
T_MIN = 3.0
OPEN, MID, CLOSE = 0, 1, 2  # 約定の時点（寄付・日中・引け）


# ---------------------------------------------------------------- データ


def to_wide(px: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """始値・高値・安値・終値を、配当込みに調整した表（行は日付、列は銘柄）にする。"""
    f = px["adj_close"] / px["close"]
    d = {}
    for name, col in [("O", "open"), ("H", "high"), ("L", "low"), ("C", "close")]:
        v = (px[col] * f).where(px[col] > 0)  # 始値0などの欠けたデータは使わない
        d[name] = px.assign(v=v).pivot(index="date", columns="ticker", values="v")
    d["V"] = px.pivot(index="date", columns="ticker", values="volume").astype(float)
    return d


def load_stocks(m: str) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, pd.Series]:
    """(価格の表, その月に指数採用だったか, 基準 ETF の終値)"""
    mem = load_members()
    names = sorted(set(mem.loc[mem["index"] == INDEX[m], "yf_ticker"]) - REUSED)
    frames = []
    for path in (db_path(), db_path().parent / "research.db"):
        conn = db.connect(path)
        frames.append(db.load_prices(conn, [*names, BENCH[m]]))
        conn.close()
    px = pd.concat(frames, ignore_index=True).drop_duplicates(["ticker", "date"])
    px = px[px["date"] <= END].sort_values(["ticker", "date"]).reset_index(drop=True)
    issues = check_prices(px, dict.fromkeys(px["ticker"].unique(), m))
    bad = issues[(issues["severity"] == "error") & (issues["check_name"] != "stale")]
    px = px[~px["ticker"].isin(set(bad["ticker"]))].reset_index(drop=True)
    px["member"] = membership_mask(px, mem, INDEX[m])
    bench = px[px["ticker"] == BENCH[m]].set_index("date")["adj_close"]
    px = px[px["ticker"] != BENCH[m]].reset_index(drop=True)
    d = to_wide(px)
    member = px.pivot(index="date", columns="ticker", values="member")
    member = member.where(member.notna(), False).astype(bool)
    # 出来高のない日（売買できない日）は対象外。200日の履歴がそろってから使う
    member &= (d["V"] > 0) & (d["C"].notna().cumsum() >= 200)
    return d, member, bench


def load_index_prices() -> pd.DataFrame:
    conn = db.connect(INDEX_DB)
    want = [*INDEX_TICKERS, *TOKYO_SP500]
    missing = sorted(set(want) - set(db.last_dates(conn)))
    if missing:
        got = YFinanceSource().fetch(missing, start=date(1990, 1, 1))
        for t, g in got.groupby("ticker"):
            db.replace_prices(conn, str(t), clean_prices(g)[0])
        conn.commit()
    px = db.load_prices(conn, want)
    conn.close()
    return px[px["date"] <= END].reset_index(drop=True)


def indicators(d: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    C, H, L, V = d["C"], d["H"], d["L"], d["V"]
    x = {f"ma{n}": C.rolling(n, min_periods=n).mean() for n in (5, 20, 25, 200)}
    x["sd20"] = C.rolling(20, min_periods=20).std()
    diff = C.diff()
    up = diff.clip(lower=0).ewm(alpha=0.5, adjust=False, min_periods=2).mean()
    dn = (-diff).clip(lower=0).ewm(alpha=0.5, adjust=False, min_periods=2).mean()
    x["rsi2"] = (100 - 100 / (1 + up / dn)).where(dn > 0, 100.0).where(up.notna())
    x["ibs"] = ((C - L) / (H - L)).where(H > L)
    e12 = C.ewm(span=12, adjust=False, min_periods=26).mean()
    e26 = C.ewm(span=26, adjust=False, min_periods=26).mean()
    x["macd"] = e12 - e26
    x["macds"] = x["macd"].ewm(span=9, adjust=False, min_periods=9).mean()
    x["hh20"] = H.rolling(20).max().shift(1)
    x["ll10"] = L.rolling(10).min().shift(1)
    x["volr"] = V / V.rolling(20).mean().shift(1)
    x["ret5"] = C / C.shift(5) - 1
    return x


# ---------------------------------------------------------------- 取引の作成

TRADE_COLS = ["col", "et", "ep", "entry", "xt", "xp", "exit", "prio"]


def hold_trades(d, sig, exit_sig, max_days, prio, limit=None) -> pd.DataFrame:
    """終値で判定 → 翌日の寄付で買い、出口の条件が出た翌日の寄付で売る。

    limit を渡すと、翌日に limit の指値を出し、安値がそれを下回ったら約定したとみなす。
    同じ銘柄は持っている間は買い増さない。株価が途切れたら最後の終値で売る。
    """
    O, L, C = (d[k].to_numpy() for k in "OLC")
    S, X = sig.to_numpy(), exit_sig.to_numpy()
    P = prio.to_numpy()
    LM = limit.to_numpy() if limit is not None else None
    T = len(O)
    rows = []
    for j in range(O.shape[1]):
        free = -1
        for t in np.flatnonzero(S[:, j]):
            e = t + 1
            if t < free or e >= T or not np.isfinite(O[e, j]):
                continue
            ep, entry = OPEN, O[e, j]
            if LM is not None:
                if not L[e, j] < LM[t, j]:
                    continue
                if O[e, j] > LM[t, j]:
                    ep, entry = MID, LM[t, j]
            last = e
            xt = xp = None
            for s in range(e, T):
                if np.isfinite(C[s, j]):
                    last = s
                if X[s, j] or s - e + 1 >= max_days:
                    if s + 1 < T and np.isfinite(O[s + 1, j]):
                        xt, xp, px = s + 1, OPEN, O[s + 1, j]
                        break
                    if s + 1 < T and s - last < 5:
                        continue
                if s - last >= 5:
                    break
            if xt is None:
                if not np.isfinite(C[last, j]):
                    continue
                xt, xp, px = last, CLOSE, C[last, j]
            rows.append((j, e, ep, entry, xt, xp, px, P[t, j]))
            free = xt - (1 if xp == OPEN else 0)
    return pd.DataFrame(rows, columns=TRADE_COLS)


def grid_trades(mask, entry, ep, exit_, xp, prio, lag=0) -> pd.DataFrame:
    """mask が真の日に entry で買い、lag 日後に exit_ で売る（デイトレードなど）。"""
    E, X, P = entry.to_numpy(), exit_.to_numpy(), prio.to_numpy()
    M = mask.to_numpy().copy()
    if lag:
        M[-lag:] = False
        X = np.vstack([X[lag:], np.full((lag, X.shape[1]), np.nan)])
    M &= np.isfinite(E) & np.isfinite(X)
    t, j = np.nonzero(M)
    return pd.DataFrame(
        dict(zip(TRADE_COLS, [j, t, ep, E[t, j], t + lag, xp, X[t, j], P[t, j]], strict=True))
    )


def stock_tactics(d, mem, x) -> dict[str, pd.DataFrame]:
    """戦術名 → 取引の一覧。prio は小さいほど先に買う。"""
    O, H, C = d["O"], d["H"], d["C"]
    rng = np.random.default_rng(0)
    rand = pd.DataFrame(rng.random(C.shape), C.index, C.columns)
    up = mem & (C > x["ma200"])
    prev = C.shift(1)
    memp = mem.shift(1, fill_value=False)  # 前日の時点で対象だったか
    upp = up.shift(1, fill_value=False)
    gap = O / prev - 1
    never = pd.DataFrame(False, C.index, C.columns)
    wk = C.index.to_series().dt.isocalendar().week.to_numpy()
    last_of_week = np.append(wk[1:] != wk[:-1], False)
    rank5 = x["ret5"].where(mem).rank(axis=1, method="first")
    weekly = (rank5 <= SLOTS) & last_of_week[:, None]
    macd_up = (x["macd"] > x["macds"]) & (x["macd"].shift(1) <= x["macds"].shift(1))
    gc = (x["ma5"] > x["ma25"]) & (x["ma5"].shift(1) <= x["ma25"].shift(1))
    trig = O + 0.5 * (H.shift(1) - d["L"].shift(1))
    hold = hold_trades
    out = {
        "S1 RSI2押し目": hold(d, up & (x["rsi2"] < 10), C > x["ma5"], 10, x["rsi2"]),
        "S2 ボリンジャー-2σ逆張り": hold(
            d, up & (C < x["ma20"] - 2 * x["sd20"]), C > x["ma20"], 20, (C - x["ma20"]) / x["sd20"]
        ),
        "S3 週間下落率 下位5銘柄": hold(d, weekly, never, 5, x["ret5"]),
        "S4 MACDゴールデンクロス": hold(d, up & macd_up, x["macd"] < x["macds"], 40, rand),
        "S5 5日/25日線ゴールデンクロス": hold(d, up & gc, x["ma5"] < x["ma25"], 60, rand),
        "S6 20日高値ブレイク": hold(
            d, up & (C > x["hh20"]) & (x["volr"] > 1.5), C < x["ll10"], 60, -x["volr"]
        ),
        "S7 上昇中に-3%の指値": hold(d, up, C > x["ma5"], 5, rand, limit=C * 0.97),
        "N1 引け買い→翌朝売り（IBS<0.1）": grid_trades(
            up & (x["ibs"] < 0.1), C, CLOSE, O, OPEN, x["ibs"], lag=1
        ),
        "D1 寄付-3%以下を買い→引け": grid_trades(memp & (gap <= -0.03), O, OPEN, C, CLOSE, gap),
        "D2 寄付+3%以上を買い→引け": grid_trades(memp & (gap >= 0.03), O, OPEN, C, CLOSE, -gap),
        "D3 値幅ブレイク→引け": grid_trades(
            upp & (H >= trig) & (trig > O), trig, MID, C, CLOSE, rand
        ),
        "（参考）毎日 寄付買い→引け": grid_trades(memp, O, OPEN, C, CLOSE, rand),
        "（参考）毎日 引け買い→翌朝": grid_trades(mem, C, CLOSE, O, OPEN, rand, lag=1),
    }
    return out


def index_tactics(d, x) -> dict[str, pd.DataFrame]:
    O, C = d["O"], d["C"]
    ok = x["ma200"].notna()
    zero = C * 0
    m = C.index.to_period("M")
    to_end = pd.Series(np.arange(len(C)), C.index).groupby(m).transform("max") - np.arange(len(C))
    tom = pd.DataFrame(((to_end == 1) & (m != m[-1])).to_numpy()[:, None], C.index, C.columns)
    up = ok & (C > x["ma200"])
    # 終値で判定して、その日の引けで買う前提（引け直前の値で判断する）
    n = len(C)
    c = C.to_numpy()[:, 0]
    ib = x["ibs"].to_numpy()[:, 0]
    rows, t = [], 0
    okv = ok.to_numpy()[:, 0]
    while t < n - 1:
        if okv[t] and ib[t] < 0.2:
            s = t + 1
            while s < n - 1 and not ib[s] > 0.8 and s - t < 10:
                s += 1
            rows.append((0, t, CLOSE, c[t], s, CLOSE, c[s], 0.0))
            t = s
        else:
            t += 1
    ibs = pd.DataFrame(rows, columns=TRADE_COLS)
    return {
        "I1 RSI2押し目（200日線より上）": hold_trades(
            d, up & (x["rsi2"] < 10), C > x["ma5"], 10, zero
        ),
        "I2 IBS<0.2で引け買い→IBS>0.8": ibs,
        "I3 月替わり（月末2日前の引け→翌月3日目）": grid_trades(
            tom & ok, C, CLOSE, C, CLOSE, zero, lag=4
        ),
        "I4 毎日 引け買い→翌朝": grid_trades(ok, C, CLOSE, O, OPEN, zero, lag=1),
        "I5 毎日 寄付買い→引け": grid_trades(ok, O, OPEN, C, CLOSE, zero),
    }


# ---------------------------------------------------------------- 集計


def net(tr: pd.DataFrame, cost: float) -> pd.Series:
    return tr["exit"] * (1 - cost) / (tr["entry"] * (1 + cost)) - 1


def cluster_t(r: np.ndarray, group: np.ndarray) -> float:
    """平均が0かどうかの t 値。同じ月の取引は似た動きをするので、月単位でまとめて誤差を測る。"""
    if len(r) < 10:
        return float("nan")
    e = pd.Series(r - r.mean()).groupby(group).sum().to_numpy()
    g = len(e)
    if g < 6:
        return float("nan")
    se = np.sqrt((e**2).sum() * g / (g - 1)) / len(r)
    return float(r.mean() / se) if se > 0 else float("nan")


def market_path(d, mem) -> tuple[np.ndarray, np.ndarray]:
    """対象銘柄の均等平均の値動き。(寄付時点, 引け時点) の累積値。"""
    prev = mem.shift(1, fill_value=False)
    night = (d["O"] / d["C"].shift(1) - 1).where(prev).clip(-0.2, 0.2).mean(axis=1).fillna(0)
    day = (d["C"] / d["O"] - 1).where(prev).clip(-0.2, 0.2).mean(axis=1).fillna(0)
    close = ((1 + night) * (1 + day)).cumprod()
    return (close / (1 + day)).to_numpy(), close.to_numpy()


def excess(tr: pd.DataFrame, mo: np.ndarray, mc: np.ndarray) -> np.ndarray:
    """同じ期間に対象銘柄を均等に持った場合を、どれだけ上回ったか（コスト前）。"""

    def at(t, p):
        return np.where(p == OPEN, mo[t], mc[t])

    et, xt = tr["et"].to_numpy(), tr["xt"].to_numpy()
    if (tr["ep"] == MID).any():  # 日中に約定する戦術は、市場平均を同じ時点で測れない
        return np.full(len(tr), np.nan)
    b0 = at(et, tr["ep"].to_numpy())
    return (tr["exit"] / tr["entry"] - 1).to_numpy() - (at(xt, tr["xp"].to_numpy()) / b0 - 1)


def portfolio(tr, C: np.ndarray, cost: float, slots: int = SLOTS) -> tuple[np.ndarray, np.ndarray]:
    """資産を slots 等分して運用する。(日々の資産, 実際に行った取引の行番号)"""
    T = len(C)
    order = tr.sort_values(["et", "ep", "prio"], kind="stable")
    by = {k: g for k, g in order.groupby(["et", "ep"])}
    cash, eq, taken = 1.0, np.ones(T), []
    pos: list[dict] = []
    for t in range(T):
        base = cash + sum(p["u"] * p["mark"] for p in pos)
        for ph in (OPEN, MID, CLOSE):
            for p in [p for p in pos if (p["xt"], p["xp"]) == (t, ph)]:
                cash += p["u"] * p["exit"] * (1 - cost)
                pos.remove(p)
            g = by.get((t, ph))
            if g is None or len(pos) >= slots:
                continue
            for r in g.head(slots * 4).itertuples():
                if len(pos) >= slots:
                    break
                if any(p["j"] == r.col for p in pos):
                    continue
                amt = min(base / slots, cash)
                if amt <= base * 0.01:
                    break
                cash -= amt
                u = amt / (r.entry * (1 + cost))
                pos.append(
                    {"j": r.col, "u": u, "xt": r.xt, "xp": r.xp, "exit": r.exit, "mark": r.entry}
                )
                taken.append(r.Index)
        for p in pos:
            if np.isfinite(C[t, p["j"]]):
                p["mark"] = C[t, p["j"]]
        eq[t] = cash + sum(p["u"] * p["mark"] for p in pos)
    return eq, np.array(taken, dtype=int)


def after_tax(eq: pd.Series) -> float:
    """年ごとの利益に課税（損失は3年繰越）した年率。短期売買なので毎年すべて実現するとみなす。"""
    y = eq.groupby(eq.index.year).last()
    ret = y / y.shift(1).fillna(eq.iloc[0]) - 1
    w, carry = 1.0, [0.0, 0.0, 0.0]
    for r in ret:
        g = w * r
        w += g
        if g < 0:
            carry = [*carry[1:], -g]
            continue
        for i in range(3):
            use = min(g, carry[i])
            carry[i] -= use
            g -= use
        carry = [*carry[1:], 0.0]
        w -= TAX * g
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    return max(w, 1e-9) ** (1 / yrs) - 1


def hold_after_tax(px: pd.Series) -> float:
    """買って持ち続け、最後に売って課税した年率。"""
    g = px.iloc[-1] / px.iloc[0] - 1
    yrs = (px.index[-1] - px.index[0]).days / 365.25
    return (1 + g - TAX * max(g, 0)) ** (1 / yrs) - 1


def maxdd(eq: pd.Series) -> float:
    return float((eq / eq.cummax() - 1).min())


def pct(v: float, n: int = 1) -> str:
    return "" if v is None or not np.isfinite(v) else f"{v:+.{n}%}"


def evaluate(name, tr, d, idx, bench, cost, path, split, slots=SLOTS) -> tuple[dict, dict]:
    tr = tr.reset_index(drop=True)
    dates = idx[tr["et"].to_numpy()]
    month = (dates.year * 12 + dates.month).to_numpy()
    g = (tr["exit"] / tr["entry"] - 1).to_numpy()
    n = net(tr, cost).to_numpy()
    old = dates < split
    ex = excess(tr, *path) if path is not None else None
    C = d["C"].to_numpy()
    cagr, atax, dd = {}, {}, {}
    taken_all = None
    for p, sel in [("全", slice(None)), ("学", old), ("検", ~old)]:
        sub = tr[sel] if p != "全" else tr
        eq, taken = portfolio(sub, C, cost, slots)
        s = pd.Series(eq, idx)
        lo, hi = {"全": (None, None), "学": (None, split), "検": (split, None)}[p]
        s = s.loc[lo:hi]
        b = bench.loc[lo:hi].dropna()
        if p != "検":  # 指標の準備期間（取引のない先頭）を除く
            s = s.loc[idx[int(tr["et"].min())] :]
            b = b.loc[idx[int(tr["et"].min())] :]
        yrs = (s.index[-1] - s.index[0]).days / 365.25
        cagr[p] = (s.iloc[-1] / s.iloc[0]) ** (1 / yrs) - 1
        atax[p], dd[p] = after_tax(s), maxdd(s)
        atax["B" + p] = hold_after_tax(b)
        if p == "全":
            taken_all = taken
    t_net = cluster_t(n, month)
    c1a = n[old].mean() > 0 and n[~old].mean() > 0
    c1b = t_net >= T_MIN
    c1c = atax["学"] > 0 and atax["検"] > 0
    lv2 = atax["学"] > atax["B学"] and atax["検"] > atax["B検"]
    row = {
        "戦術": name,
        "回数": len(tr),
        "勝率": f"{(n > 0).mean():.0%}",
        "コスト前 平均": pct(g.mean(), 2),
        "市場平均との差": pct(ex.mean(), 2) if ex is not None else "",
        "差のt値": f"{cluster_t(ex, month):.1f}" if ex is not None and ex[0] == ex[0] else "",
        "コスト後 学習": pct(n[old].mean(), 2),
        "コスト後 検証": pct(n[~old].mean(), 2),
        "t値": f"{t_net:.1f}",
        "税引後年率 学習": pct(atax["学"]),
        "税引後年率 検証": pct(atax["検"]),
        "最大DD": pct(dd["全"]),
        "ETF税引後 学習/検証": f"{pct(atax['B学'])} / {pct(atax['B検'])}",
        "レベル1": "○" if c1a and c1b and c1c else "×",
        "レベル2": "○" if lv2 else "×",
    }
    info = {"tr": tr, "taken": taken_all, "gross": g, "breakeven": g.mean() / 2}
    info |= {"lv1": c1a and c1b and c1c, "lv2": lv2, "cagr": cagr}
    return row, info


def cost_table(infos: dict, idx, split, market: str) -> pd.DataFrame:
    rows = []
    for name, i in infos.items():
        row = {"戦術": name, "損益分岐の片道コスト": f"{i['breakeven']:+.3%}"}
        month = idx[i["tr"]["et"].to_numpy()]
        month = (month.year * 12 + month.month).to_numpy()
        for c in COST_GRID + ([COST["US"]] if market == "US" else []):
            n = net(i["tr"], c).to_numpy()
            row[f"片道{c:.2%}"] = f"{n.mean():+.2%} (t={cluster_t(n, month):.1f})"
        rows.append(row)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 追加の点検（結果を見た後）


def stat_row(tr, idx, cost) -> dict:
    n = net(tr, cost).to_numpy()
    if len(n) < 10:
        return {"回数": len(n)}
    dt = idx[tr["et"].to_numpy()]
    t = cluster_t(n, (dt.year * 12 + dt.month).to_numpy())
    out = {"回数": len(n), "勝率": f"{(n > 0).mean():.0%}", "1回平均": pct(n.mean(), 2)}
    return out | {"t値": f"{t:.1f}", "最悪の1回": pct(n.min())}


def spy_signals(d) -> dict[str, tuple[pd.Series, pd.Series, int]]:
    """SPY の終値で判定した (買いの合図, 売りの合図, 最長日数)。"""
    x = indicators(d)
    c = d["C"].iloc[:, 0]
    ma200, ma5 = x["ma200"].iloc[:, 0], x["ma5"].iloc[:, 0]
    rsi, ibs = x["rsi2"].iloc[:, 0], x["ibs"].iloc[:, 0]
    return {
        "I1 RSI2押し目": ((c > ma200) & (rsi < 10), c > ma5, 10),
        "I2 IBS": (ma200.notna() & (ibs < 0.2), ibs > 0.8, 10),
    }


def next_open_trades(buy, sell, max_days, px_open: pd.Series) -> pd.DataFrame:
    """米国の終値の合図を、その次に市場が開く日の始値で売買する。

    米国の日付 D の引けは、日本では D+1 の早朝。そのため東証の ETF では、D より後の最初の
    営業日の寄付（9時）で約定する。
    """
    o = px_open.dropna()
    od = o.index
    rows = []
    sig = buy.index
    i, n = 0, len(sig)
    while i < n:
        if not buy.iloc[i]:
            i += 1
            continue
        e = od.searchsorted(sig[i], side="right")
        j = i + 1
        while j < n and not sell.iloc[j] and j - i < max_days:
            j += 1
        if j >= n or e >= len(od):
            break
        xd = od.searchsorted(sig[j], side="right")
        if xd >= len(od):
            break
        if xd > e and sig[i] >= od[0]:
            rows.append((0, e, OPEN, o.iloc[e], xd, OPEN, o.iloc[xd], 0.0))
        i = j
    return pd.DataFrame(rows, columns=TRADE_COLS)


def explore(px: pd.DataFrame) -> list[str]:
    """レベル1に合格した SPY の戦術が、本当に使えるかの点検。合否の判定には使わない。"""
    out = ["## 追加の点検: SPY の押し目買い（結果を見た後に行ったもの。判定には使わない）", ""]
    d = to_wide(px[px["ticker"] == "SPY"])
    idx = d["C"].index
    sigs = spy_signals(d)
    base = index_tactics(d, indicators(d))
    sets = {
        "I1（翌日の始値）": base["I1 RSI2押し目（200日線より上）"],
        "I2（当日の引け。元の条件）": base["I2 IBS<0.2で引け買い→IBS>0.8"],
        "I2（翌日の始値）": next_open_trades(*sigs["I2 IBS"], d["O"].iloc[:, 0]),
    }
    rows = []
    for name, tr in sets.items():
        yr = idx[tr["et"].to_numpy()].year
        for lo, hi in [(1993, 1999), (2000, 2009), (2010, 2015), (2016, 2022), (2023, 2026)]:
            sub = tr[(yr >= lo) & (yr <= hi)]
            days = (sub["xt"] - sub["et"]).mean()
            rows.append(
                {"戦術": name, "期間": f"{lo}〜{hi}"}
                | stat_row(sub, idx, 0.001)
                | {"平均日数": f"{days:.1f}"}
            )
    out += ["### 時期ごと（片道0.1%）", "", pd.DataFrame(rows).to_markdown(index=False), ""]

    rows = []
    for t in TOKYO_SP500:
        w = to_wide(px[px["ticker"] == t])
        o, c = w["O"].iloc[:, 0], w["C"].iloc[:, 0]
        for name, sg in sigs.items():
            tr = next_open_trades(*sg, o)
            oi = o.dropna().index
            cc = c.reindex(oi).ffill()
            first = oi[int(tr["et"].min())]
            for cost in (0.0, 0.0005, 0.001):
                eq, _ = portfolio(tr, cc.to_numpy()[:, None], cost, 1)
                s = pd.Series(eq, oi).loc[first:]
                inpos = (tr["xt"] - tr["et"]).sum() / len(s)
                # 保有日の割合と同じ比率だけ、ETF をずっと持った場合（残りは現金、毎日調整）
                part = (1 + cc.loc[first:].pct_change().fillna(0) * inpos).cumprod()
                rows.append(
                    {"対象": f"{t}（{first:%Y-%m}〜）", "戦術": name, "片道": f"{cost:.2%}"}
                    | stat_row(tr, oi, cost)
                    | {
                        "税引後年率": pct(after_tax(s)),
                        "最大DD": pct(maxdd(s)),
                        "保有している日": f"{inpos:.0%}",
                        "持ち続けた場合（税引後）": pct(hold_after_tax(cc.loc[first:])),
                        "持ち続けた場合の最大DD": pct(maxdd(cc.loc[first:])),
                        "同じ割合だけ持ち続けた場合": pct(hold_after_tax(part)),
                        "その最大DD": pct(maxdd(part)),
                    }
                )
    out += ["### 日本から低コストで売買する形（SPY の終値で判定 → 次の東証の寄付で売買）", ""]
    out += [pd.DataFrame(rows).to_markdown(index=False), ""]
    return out


# ---------------------------------------------------------------- 繰り返しと倍賭け


def repeat_prob(r, block=1, ns=(1, 5, 10, 20, 50, 100, 200, 500), n_sim=20000) -> dict:
    """N回繰り返した後に合計がプラスになる確率。

    実績は、続けて起きた block 回をまとめて取り出す（不調が続く時期を崩さないため）。
    """
    rng = np.random.default_rng(0)
    out = {}
    for n in ns:
        tot = np.zeros(n_sim)
        left = n
        while left > 0:
            k = min(block, left)
            st = rng.integers(0, len(r), n_sim)
            for i in range(k):
                tot += r[(st + i) % len(r)]
            left -= k
        out[n] = float((tot > 1e-12).mean())
    return out


def betting(r: np.ndarray, mode: str, n=250, n_sim=20000, base=0.1) -> dict:
    """賭け方の比較。資金1で始め、1回に資金の base 分を投じる。

    fixed: 毎回、初期資金の10% / double: 負けたら次の金額を2倍（勝ったら元に戻す。手持ちが上限）
    """
    rng = np.random.default_rng(1)
    w, bet = np.ones(n_sim), np.full(n_sim, base)
    low = np.ones(n_sim)
    wins = np.zeros(n_sim)
    for _ in range(n):
        amt = np.minimum(bet, np.maximum(w, 0))
        x = rng.choice(r, n_sim)
        w = w + amt * x
        wins += x > 0
        low = np.minimum(low, w)
        if mode == "double":
            bet = np.where(x > 0, base, np.minimum(bet * 2, np.maximum(w, 0)))
    return {
        "平均": w.mean(),
        "中央値": np.median(w),
        "プラスの割合": (w > 1).mean(),
        "下位5%": np.quantile(w, 0.05),
        "途中で-20%以下になった割合": (low < 0.8).mean(),
    }


def synthetic(win: float, gain: float, loss: float) -> np.ndarray:
    n = 10000
    k = round(n * win)
    return np.r_[np.full(k, gain), np.full(n - k, -loss)]


def repeat_section(named: dict[str, np.ndarray]) -> list[str]:
    rows = []
    for name, r in named.items():
        p = repeat_prob(r, 1 if name.startswith("架空") else 20)
        row = {"1回の損益": name, "勝率": f"{(r > 0).mean():.0%}", "1回平均": pct(r.mean(), 2)}
        rows.append(row | {f"{k}回後": f"{v:.0%}" for k, v in p.items()})
    out = ["### N回繰り返した後に、合計がプラスになっている確率", ""]
    out += [pd.DataFrame(rows).to_markdown(index=False), ""]
    rows = []
    for name, r in named.items():
        for mode, lab in [("fixed", "毎回同じ金額"), ("double", "負けたら2倍")]:
            b = betting(r, mode)
            row = {"1回の損益": name, "賭け方": lab}
            rows.append(
                row | {k: (f"{v:.0%}" if "割合" in k else f"{v - 1:+.1%}") for k, v in b.items()}
            )
    out += ["### 「負けたら金額を増やして取り返す」は効くか（250回、1回に資金の10%）", ""]
    out += [pd.DataFrame(rows).to_markdown(index=False), ""]
    return out


# ---------------------------------------------------------------- 実行


def main() -> int:
    out: list[str] = []
    verdict = []
    samples: dict[str, np.ndarray] = {
        "架空: 勝率60%・+2%/-3.2%（勝率は高いが期待値マイナス）": synthetic(0.60, 0.02, 0.032),
        "架空: 勝率60%・+2%/-2%（期待値+0.4%）": synthetic(0.60, 0.02, 0.02),
        "架空: 勝率40%・+4%/-2%（勝率は低いが期待値+0.4%）": synthetic(0.40, 0.04, 0.02),
    }
    for m in ("JP", "US"):
        d, mem, bench = load_stocks(m)
        idx = d["C"].index
        x = indicators(d)
        path = market_path(d, mem)
        rows, infos = [], {}
        for name, tr in stock_tactics(d, mem, x).items():
            row, info = evaluate(name, tr, d, idx, bench, COST[m], path, SPLIT)
            rows.append(row)
            infos[name] = info
            print(m, name, row["コスト前 平均"], row["t値"], flush=True)
            if not name.startswith("（参考）"):
                verdict.append((m, name, info["lv1"], info["lv2"]))
        title = "日本株（当時の日経225）" if m == "JP" else "米国株（当時の S&P500）"
        out += [f"## {title} 片道コスト {COST[m]:.2%}", "", f"- 対象日: {idx[0]:%Y-%m-%d}〜"]
        out[-1] += f"{idx[-1]:%Y-%m-%d}、銘柄数（のべ）{d['C'].shape[1]}"
        out += ["", pd.DataFrame(rows).to_markdown(index=False), ""]
        out += ["### コストを変えたときの1回平均（カッコ内は t 値）", ""]
        out += [cost_table(infos, idx, SPLIT, m).to_markdown(index=False), ""]
        for key in ("S1 RSI2押し目", "D1 寄付-3%以下を買い→引け"):
            i = infos[key]
            lab = "日本株" if m == "JP" else "米国株"
            tk = i["tr"].loc[i["taken"]]  # 5銘柄の運用で実際に行った取引（時間順）
            samples[f"実績: {lab} {key}（片道{COST[m]:.2%}）"] = net(tk, COST[m]).to_numpy()

    px = load_index_prices()
    out += ["## 指数・ETF（1本だけを売買、長い期間）", ""]
    out += ["- 片道コスト0.1%。学習は2015年まで、検証は2016年から。`^N225` は指数なので参考", ""]
    rows, ctabs = [], []
    for t in INDEX_TICKERS:
        d = to_wide(px[px["ticker"] == t])
        if t == "^N225":
            d["V"] = d["C"] * 0 + 1
        idx = d["C"].index
        bench = d["C"].iloc[:, 0]
        infos = {}
        for name, tr in index_tactics(d, indicators(d)).items():
            sp = pd.Timestamp("2016-01-01")
            row, info = evaluate(name, tr, d, idx, bench, 0.001, None, sp, slots=1)
            row = {"対象": f"{t}（{idx[0]:%Y}〜）"} | row
            rows.append({k: v for k, v in row.items() if k not in ("市場平均との差", "差のt値")})
            infos[f"{t} {name}"] = info
            if t == "SPY" and name[:2] in ("I1", "I2"):
                samples[f"実績: SPY {name}（片道0.10%）"] = net(info["tr"], 0.001).to_numpy()
            if t != "^N225" and not name.startswith(("I4", "I5")):
                verdict.append((t, name, info["lv1"], info["lv2"]))
        ctabs.append(cost_table(infos, idx, None, "IDX"))
    out += [pd.DataFrame(rows).to_markdown(index=False), ""]
    out += ["### コストを変えたときの1回平均（カッコ内は t 値）", ""]
    out += [pd.concat(ctabs).to_markdown(index=False), ""]

    out += explore(px)
    out += ["## 繰り返せば勝ちに転じるか", ""] + repeat_section(samples)
    ok1 = [f"{m} {n}" for m, n, a, _ in verdict if a]
    ok2 = [f"{m} {n}" for m, n, _, b in verdict if b]
    head = [
        f"# スイング・デイトレードの戦術の横並び検証（{date.today():%Y-%m-%d}）",
        "",
        "- 合格基準は結果を見る前に決めた（`scripts/experiments/short_term.py` の冒頭）",
        "- 個別株は当時の指数採用銘柄だけ（後知恵を避ける）。配当込み、為替は考えない",
        "- 1321.T・1306.T は Yahoo の古い株価が壊れていたため、最初の実行の後に対象から外した",
        "- 「架空」は合計がちょうど0ならプラスに数えないため、少ない回数では確率が上下する",
        "- 「市場平均との差」は、同じ期間に対象銘柄を均等に持った場合との差（コスト前）",
        "",
        "## 判定",
        "",
        f"- 判定した組み合わせ: {len(verdict)}",
        f"- レベル1（繰り返せば勝ちに転じる）に合格: {len(ok1)} — {'、'.join(ok1) or 'なし'}",
        f"- レベル2（ETF 保有に勝つ）に合格: {len(ok2)} — {'、'.join(ok2) or 'なし'}",
        "",
    ]
    p = PROJECT_ROOT / "docs" / "backtests" / f"{date.today():%Y-%m-%d}_short-term.md"
    p.write_text("\n".join(head + out), encoding="utf-8")
    print(f"レポート: {p.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
