"""検証ループ（experiments/log.md）の評価の仕組み。前提と合格ラインは docs/research.md の 3・9 節。

流れ:
1. 戦略が「候補の取引」を作る（hold_trades / grid_trades。終値で判定 → 翌営業日の始値で約定など）
2. simulate_year() が、資金3万円で1年ずつ運用する。証券会社ごとのコスト・1株単位・最低注文額、
   同時保有数、NISA の年間枠（超えた分は特定口座で課税）を再現する
3. 年ごとの結果をつないで、期間ごとの指標・ベンチマーク・ウォークフォワード・合否を出す

毎年1月に資金を3万円に戻して運用する（少額の前提を保つため）。年をまたぐ保有は12月の最終日の
終値で手放したことにする。成績は年ごとのリターンをつないで計算する。
"""

# ruff: noqa: E741
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

TAX = 0.20315  # 特定口座の税率
NISA_FRAME = 2_400_000  # 成長投資枠（年間、円）
CAPITAL_JPY = 30_000
OPEN, CLOSE = 0, 1  # 約定の時点（寄付き・大引け）
TRADE_COLS = ["j", "et", "ep", "entry", "entry_raw", "xt", "xp", "exit", "prio"]


# ---------------------------------------------------------------- 証券会社


@dataclass(frozen=True)
class Broker:
    """証券会社ごとの売買の条件。コストはすべて片道の割合。"""

    name: str
    market: str
    cost_nisa: float  # NISA 口座で売買するときの片道コスト
    cost_tax: float  # 特定口座で売買するときの片道コスト
    fx_fee_jpy: float = 0.0  # 1ドルあたりの為替手数料（円）。売買のたびにかかる
    whole_shares: bool = False  # True なら1株単位（False なら金額指定で端数も買える）
    min_order_jpy: float = 0.0  # 1回の最低注文金額（円）
    slip: float = 0.0  # 滑り（狙った価格と約定価格のずれ）

    def one_way(self, nisa: bool, usdjpy: float = 1.0) -> float:
        c = (self.cost_nisa if nisa else self.cost_tax) + self.slip
        if self.fx_fee_jpy:
            c += self.fx_fee_jpy / usdjpy
        return c


def make_broker(name: str, market: str, *, etf: bool = False, extra_slip: float = 0.0) -> Broker:
    """docs/research.md の 3 節の表どおりの条件。

    etf=True は指数 ETF を売買する場合。SBI では東証の安い ETF（TOPIX の 1475.T、S&P500 の
    1655.T など。1口数百〜数千円、手数料0円）で代用する前提で、端数の問題は無視し、板の
    スプレッドとして滑り0.05%を置く。
    """
    if name == "PayPay":
        if market == "JP":
            b = Broker("PayPay", "JP", 0.005, 0.005, min_order_jpy=1_000)
        else:
            b = Broker("PayPay", "US", 0.007, 0.007, fx_fee_jpy=0.35, min_order_jpy=1_000)
    elif name == "SBI":
        if etf:
            b = Broker("SBI", market, 0.0, 0.0, slip=0.0005)
        elif market == "JP":
            b = Broker("SBI", "JP", 0.0, 0.0, whole_shares=True)  # S株: 始値・終値そのもので約定
        else:
            b = Broker("SBI", "US", 0.0, 0.00495, whole_shares=True, slip=0.0005)
    else:
        raise ValueError(name)
    return replace(b, slip=b.slip + extra_slip)


# ---------------------------------------------------------------- 価格の表


@dataclass
class Panel:
    """1つの市場の株価（行は日付、列は銘柄）。

    O/H/L/C は配当込みに調整した値（リターンの計算用）。Oraw/Craw は当時の実際の株価
    （1株単位で何株買えるかの計算用）。member はその日に売買の対象だったか。
    fx はドル円（日本株は 1.0）。
    """

    O: pd.DataFrame
    H: pd.DataFrame
    L: pd.DataFrame
    C: pd.DataFrame
    Oraw: pd.DataFrame
    Craw: pd.DataFrame
    V: pd.DataFrame
    member: pd.DataFrame
    fx: pd.Series
    market: str

    @property
    def dates(self) -> pd.DatetimeIndex:
        return pd.DatetimeIndex(self.C.index)

    def year_bounds(self, year: int) -> tuple[int, int] | None:
        idx = np.flatnonzero(self.dates.year == year)
        return (int(idx[0]), int(idx[-1])) if len(idx) else None


def build_panel(
    px: pd.DataFrame, member: pd.Series | None, fx: pd.Series | None, market: str
) -> Panel:
    """db.load_prices() の形（縦長）から Panel を作る。member は px と同じ行の真偽値。"""
    px = px.sort_values(["ticker", "date"]).reset_index(drop=True)
    split = px["split"].fillna(0).replace(0, 1.0)
    # 当時の実際の株価 = 分割調整済みの株価 × (その日より後の分割比率の積)
    after = split.groupby(px["ticker"]).transform(lambda s: s[::-1].cumprod()[::-1]) / split
    f = (px["adj_close"] / px["close"]).where(px["close"] > 0)

    def wide(v: pd.Series) -> pd.DataFrame:
        return px.assign(v=v).pivot(index="date", columns="ticker", values="v")

    ok = {c: px[c].where(px[c] > 0) for c in ("open", "high", "low", "close")}
    C = wide(ok["close"] * f)
    m = wide(member.astype(float)).fillna(0).astype(bool) if member is not None else C.notna()
    fxs = fx.reindex(C.index).ffill().bfill() if fx is not None else pd.Series(1.0, C.index)
    return Panel(
        O=wide(ok["open"] * f),
        H=wide(ok["high"] * f),
        L=wide(ok["low"] * f),
        C=C,
        Oraw=wide(ok["open"] * after),
        Craw=wide(ok["close"] * after),
        V=wide(px["volume"].astype(float)),
        member=m,
        fx=fxs,
        market=market,
    )


# ---------------------------------------------------------------- 指標（列ごとに計算）


def sma(C: pd.DataFrame, n: int) -> pd.DataFrame:
    return C.rolling(n, min_periods=n).mean()


def rsi(C: pd.DataFrame, n: int) -> pd.DataFrame:
    """Wilder の RSI（0〜100）。indicators.rsi() を表全体に当てたもの。"""
    diff = C.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-diff).clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    out = 100 - 100 / (1 + up / dn)
    return out.where(dn != 0, 100.0).where(up.notna())


# ---------------------------------------------------------------- 候補の取引


def hold_trades(
    p: Panel,
    sig: pd.DataFrame,
    exit_sig: pd.DataFrame,
    max_days: int,
    prio: pd.DataFrame,
) -> pd.DataFrame:
    """終値で sig が出たら翌営業日の寄付きで買い、exit_sig が出た翌営業日の寄付きで売る。

    max_days 日持ったら売る。持っている間に同じ銘柄の買いは出さない。株価が5日以上途切れたら、
    最後の終値で売ったことにする（上場廃止など）。prio は小さいほど優先して買う。
    """
    O, C, Oraw = (x.to_numpy() for x in (p.O, p.C, p.Oraw))
    S = (sig & p.member).fillna(False).to_numpy(dtype=bool)
    X = exit_sig.fillna(False).to_numpy(dtype=bool)
    P = prio.to_numpy(dtype=float)
    T = len(O)
    rows = []
    for j in range(O.shape[1]):
        free = -1
        for t in np.flatnonzero(S[:, j]):
            e = t + 1
            if t < free or e >= T or not np.isfinite(O[e, j]):
                continue
            last, xt = e, None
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
            rows.append((j, e, OPEN, O[e, j], Oraw[e, j], xt, xp, px, P[t, j]))
            free = xt - (1 if xp == OPEN else 0)
    return pd.DataFrame(rows, columns=TRADE_COLS)


def grid_trades(
    p: Panel, mask: pd.DataFrame, entry_at: int, exit_at: int, lag: int, prio: pd.DataFrame
) -> pd.DataFrame:
    """mask が真の日 t に entry_at（OPEN/CLOSE）で買い、t+lag 日の exit_at で売る。

    例: 夜だけ持つ = (CLOSE, OPEN, lag=1)。月末月初 = (CLOSE, CLOSE, lag=N)。
    """
    price = {OPEN: (p.O, p.Oraw), CLOSE: (p.C, p.Craw)}
    E, ER = (x.to_numpy() for x in price[entry_at])
    X = price[exit_at][0].to_numpy()
    M = (mask & p.member).fillna(False).to_numpy(dtype=bool).copy()
    if lag:
        M[-lag:] = False
        X = np.vstack([X[lag:], np.full((lag, X.shape[1]), np.nan)])
    M &= np.isfinite(E) & np.isfinite(X)
    t, j = np.nonzero(M)
    P = prio.to_numpy(dtype=float)
    return pd.DataFrame(
        {
            "j": j,
            "et": t,
            "ep": entry_at,
            "entry": E[t, j],
            "entry_raw": ER[t, j],
            "xt": t + lag,
            "xp": exit_at,
            "exit": X[t, j],
            "prio": P[t, j],
        }
    )


# ---------------------------------------------------------------- 1年分の運用


@dataclass
class YearResult:
    equity: pd.Series  # 日々の資産（その市場の通貨）
    exposure: pd.Series  # 日々の投資比率（0〜1）
    trades: pd.DataFrame
    capital: float  # 年初の資金（その市場の通貨）


def index_candidates(cands: pd.DataFrame) -> dict[tuple[int, int], np.ndarray]:
    """(約定日, 約定の時点) → 候補の行番号（優先順）。"""
    order = cands.sort_values(["et", "ep", "prio"], kind="stable")
    return {k: g.index.to_numpy() for k, g in order.groupby(["et", "ep"])}


def simulate_year(
    cands: pd.DataFrame,
    cidx: dict[tuple[int, int], np.ndarray],
    p: Panel,
    brk: Broker,
    year: int,
    *,
    slots: int,
    nisa: bool = True,
    capital_jpy: float = CAPITAL_JPY,
) -> YearResult | None:
    """資金 capital_jpy で1年間運用する。資産を slots 等分して、優先順に買う。

    NISA を使う場合、その年の買付額（円）が240万円に達するまでは NISA（非課税、コストは
    cost_nisa）、超えた分は特定口座（cost_tax、利益に20.315%。同じ年の損益は相殺し、
    売るたびに源泉徴収の額を調整する）とする。
    """
    b = p.year_bounds(year)
    if b is None:
        return None
    t0, t1 = b
    C, fx = p.C.to_numpy(), p.fx.to_numpy()
    J, ENT, ENR = (cands[c].to_numpy() for c in ("j", "entry", "entry_raw"))
    XT, XP, EXT = (cands[c].to_numpy() for c in ("xt", "xp", "exit"))
    cols = p.C.columns
    cap = capital_jpy / fx[t0]
    cash = cap
    pos: dict[int, dict] = {}
    frame = ytd = withheld = 0.0
    eq, expo, done = np.empty(t1 - t0 + 1), np.empty(t1 - t0 + 1), []

    def close_pos(j: int, t: int, px: float) -> None:
        nonlocal cash, ytd, withheld
        q = pos.pop(j)
        proceeds = q["u"] * px * (1 - brk.one_way(q["nisa"], fx[t]))
        cash += proceeds
        pnl = proceeds - q["invest"]
        if not q["nisa"]:
            ytd += pnl
            due = TAX * max(0.0, ytd)
            cash -= due - withheld
            withheld = due
        done.append(
            (cols[j], p.dates[q["et"]], p.dates[t], q["invest"], pnl, q["nisa"], t - q["et"])
        )

    for t in range(t0, t1 + 1):
        base = cash + sum(q["u"] * q["mark"] for q in pos.values())
        for ph in (OPEN, CLOSE):
            for j, q in list(pos.items()):
                if q["xt"] == t and q["xp"] == ph:
                    close_pos(j, t, q["exit"])
                elif t == t1 and ph == CLOSE:  # 年末: 最終日の終値で手放す
                    close_pos(j, t, C[t, j] if np.isfinite(C[t, j]) else q["mark"])
            if t == t1 and ph == CLOSE:
                continue
            for r in cidx.get((t, ph), ()):
                if len(pos) >= slots:
                    break
                j = int(J[r])
                if j in pos:
                    continue
                alloc = min(base / slots, cash)
                if alloc * fx[t] < max(brk.min_order_jpy, 1.0):
                    break
                use_nisa = nisa and frame + alloc * fx[t] <= NISA_FRAME
                c = brk.one_way(use_nisa, fx[t])
                if brk.whole_shares:
                    if not np.isfinite(ENR[r]) or ENR[r] <= 0:
                        continue
                    lot = ENR[r] * (1 + c)
                    n = math.floor(alloc / lot + 1e-9)
                    if n == 0:
                        continue
                    invest = n * lot
                else:
                    invest = alloc
                if use_nisa:
                    frame += invest * fx[t]
                cash -= invest
                pos[j] = {
                    "u": invest / (ENT[r] * (1 + c)),
                    "invest": invest,
                    "nisa": use_nisa,
                    "xt": XT[r],
                    "xp": XP[r],
                    "exit": EXT[r],
                    "mark": ENT[r],
                    "et": t,
                }
        for j, q in pos.items():
            if np.isfinite(C[t, j]):
                q["mark"] = C[t, j]
        held = sum(q["u"] * q["mark"] for q in pos.values())
        eq[t - t0] = cash + held
        expo[t - t0] = held / eq[t - t0] if eq[t - t0] > 0 else 0.0

    tr = pd.DataFrame(
        done, columns=["ticker", "entry_date", "exit_date", "invest", "pnl", "nisa", "days"]
    )
    # 税をそれぞれの取引に割り振る（特定口座の取引だけ。年間で利益が出た年だけ課税）
    tax = np.where(~tr["nisa"].astype(bool), TAX * tr["pnl"], 0.0) if ytd > 0 else 0.0
    tr["ret"] = tr["pnl"] / tr["invest"]  # コスト後
    tr["ret_at"] = (tr["pnl"] - tax) / tr["invest"]  # コスト・税引後
    tr["pnl_at"] = tr["pnl"] - tax
    idx = p.dates[t0 : t1 + 1]
    return YearResult(pd.Series(eq, idx), pd.Series(expo, idx), tr, cap)


# ---------------------------------------------------------------- 指標


def chain(results: Sequence[YearResult]) -> tuple[pd.Series, pd.Series, pd.DataFrame]:
    """年ごとの結果をつなぐ。(日々のリターン, 投資比率, 取引)"""
    rets, expo, trs = [], [], []
    for r in results:
        prev = r.equity.shift(1).fillna(r.capital)
        rets.append(r.equity / prev - 1)
        expo.append(r.exposure)
        trs.append(r.trades)
    if not rets:
        return pd.Series(dtype=float), pd.Series(dtype=float), pd.DataFrame()
    return pd.concat(rets), pd.concat(expo), pd.concat(trs, ignore_index=True)


def cluster_t(r: np.ndarray, group: np.ndarray) -> float:
    """平均が0より大きいかの t 値。同じ月の取引は似た動きをするので、月単位でまとめて誤差を測る。"""
    if len(r) < 10:
        return float("nan")
    e = pd.Series(r - r.mean()).groupby(group).sum().to_numpy()
    g = len(e)
    if g < 6:
        return float("nan")
    se = np.sqrt((e**2).sum() * g / (g - 1)) / len(r)
    return float(r.mean() / se) if se > 0 else float("nan")


def curve_stats(rets: pd.Series) -> dict:
    if rets.empty:
        return {"年率": np.nan, "最大DD": np.nan, "シャープ": np.nan}
    eq = (1 + rets).cumprod()
    years = max((rets.index[-1] - rets.index[0]).days + 1, 1) / 365.25
    sd = rets.std()
    return {
        "年率": float(eq.iloc[-1] ** (1 / years) - 1),
        "最大DD": float((eq / eq.cummax() - 1).min()),
        "シャープ": float(rets.mean() / sd * np.sqrt(252)) if sd > 0 else 0.0,
    }


def summarize(rets: pd.Series, expo: pd.Series, tr: pd.DataFrame) -> dict:
    out = curve_stats(rets)
    out["投資比率"] = float(expo.mean()) if len(expo) else 0.0
    out["取引数"] = len(tr)
    if len(tr):
        d = pd.to_datetime(tr["entry_date"])
        gain, loss = (
            tr.loc[tr["pnl_at"] > 0, "pnl_at"].sum(),
            -tr.loc[tr["pnl_at"] <= 0, "pnl_at"].sum(),
        )
        out |= {
            "勝率": float((tr["ret_at"] > 0).mean()),
            "期待値": float(tr["ret_at"].mean()),  # 1回あたり（コスト・税引後）
            "期待値_税前": float(tr["ret"].mean()),
            "t値": cluster_t(tr["ret_at"].to_numpy(), (d.dt.year * 12 + d.dt.month).to_numpy()),
            "PF": float(gain / loss) if loss > 0 else float("inf"),
            "保有日数": float(tr["days"].mean()),
            "NISA比率": float(tr["nisa"].astype(bool).mean()),
        }
    else:
        out |= {
            "勝率": np.nan,
            "期待値": np.nan,
            "期待値_税前": np.nan,
            "t値": np.nan,
            "PF": np.nan,
            "保有日数": np.nan,
            "NISA比率": np.nan,
        }
    out["円/年"] = out["年率"] * CAPITAL_JPY if np.isfinite(out["年率"]) else np.nan
    return out


def benchmark_rets(
    close: pd.Series, open_: pd.Series, start: str, end: str, buy_cost: float
) -> pd.Series:
    """ETF を初日の寄付きで買って持ち続けた場合の日々のリターン（NISA で非課税、売らない）。"""
    c = close[(close.index >= start) & (close.index <= end)].dropna()
    r = c.pct_change()
    first = c.index[0]
    r.iloc[0] = c.iloc[0] / open_.loc[first] * (1 - buy_cost) - 1
    return r


def risk_matched(bm: pd.Series, exposure: float) -> pd.Series:
    """ETF を exposure の割合だけ持ち、残りは現金（利息0）にした場合の日々のリターン。"""
    return bm * exposure


# ---------------------------------------------------------------- 期間とウォークフォワード

TRAIN = list(range(2015, 2022))
VALID = [2022, 2023]
TEST = [2024, 2025, 2026]
WF_FOLDS = [2018, 2019, 2020, 2021, 2022, 2023]  # 各年を、その前の3年で選んだ設定で試す


@dataclass
class GridRun:
    """1つの設定（パラメータ）の、年ごとの結果。"""

    params: dict
    years: dict[int, YearResult] = field(default_factory=dict)

    def period(self, years: Sequence[int]) -> tuple[pd.Series, pd.Series, pd.DataFrame]:
        return chain([self.years[y] for y in years if y in self.years])

    def stats(self, years: Sequence[int]) -> dict:
        return summarize(*self.period(years))


def select(
    runs: Sequence[GridRun], years: Sequence[int], max_dd: float = 0.20, min_per_year: float = 5
) -> GridRun:
    """学習の期間で「最大ドローダウンが max_dd 以内、かつ取引が年 min_per_year 回以上」のうち、
    シャープレシオが最大の設定を選ぶ。

    両方を満たす設定がなければ、回数の条件を満たすものを優先し、その中でシャープレシオが最大の
    もの。回数の条件は合格ライン（検証期間で年5回以上）と同じ。ほとんど売買しない設定は、
    値動きがほぼ0なので最大DD が小さく、シャープレシオも偶然高くなりやすいため（L01 で判明）。
    """
    scored = []
    for r in runs:
        s = r.stats(years)
        if s["取引数"] == 0:
            continue
        freq = s["取引数"] / len(years) >= min_per_year
        dd = s["最大DD"] >= -max_dd
        scored.append((freq and dd, freq, s["シャープ"], r))
    if not scored:
        return runs[0]
    scored.sort(key=lambda x: x[:3], reverse=True)
    return scored[0][3]


def walk_forward(runs: Sequence[GridRun]) -> dict:
    """WF_FOLDS の各年を、その前の3年で選んだ設定で試す。"""
    oos, is_cagr, picks = [], [], []
    for y in WF_FOLDS:
        window = [y - 3, y - 2, y - 1]
        best = select(runs, window)
        picks.append((y, best.params))
        is_cagr.append(best.stats(window)["年率"])
        oos.append(best.years[y])
    rets, expo, tr = chain(oos)
    s = summarize(rets, expo, tr)
    yearly = [curve_stats(chain([r])[0])["年率"] for r in oos]
    mean_is = float(np.nanmean(is_cagr))
    s |= {
        "プラスの年": int(sum(v > 0 for v in yearly)),
        "年ごと": yearly,
        "学習の年率": mean_is,
        "効率": s["年率"] / mean_is if mean_is > 0 else float("nan"),
        "選ばれた設定": picks,
    }
    return s


# ---------------------------------------------------------------- 合否（docs/research.md の 9.3）


def judge(
    train: dict,
    valid: dict,
    wf: dict,
    rm_valid: dict,
    robust_cost: dict,
    robust_neighbors: list[dict],
) -> dict[str, bool]:
    """合格ラインの各項目の判定。rm_valid はリスクをそろえた ETF の検証期間の成績。"""

    def pos(v) -> bool:
        return v is not None and np.isfinite(v) and v > 0

    yrs = len(VALID)
    return {
        "期待値>0": pos(valid["期待値"]),
        "WFのt≥2": bool(np.isfinite(wf["t値"]) and wf["t値"] >= 2.0),
        "年率>0": pos(valid["年率"]),
        "リスク同等ETF以上": bool(valid["年率"] >= rm_valid["年率"]),
        "最大DD≤20%": bool(train["最大DD"] >= -0.20 and valid["最大DD"] >= -0.20),
        "シャープ≥0.5": bool(valid["シャープ"] >= 0.5),
        "PF≥1.2": bool(np.isfinite(valid["PF"]) and valid["PF"] >= 1.2),
        "取引≥20": bool(valid["取引数"] >= 20 and valid["取引数"] / yrs >= 5),
        "WF 4年以上プラス": bool(wf["プラスの年"] >= 4),
        "WF効率≥0.5": bool(np.isfinite(wf["効率"]) and wf["効率"] >= 0.5),
        "コスト+0.1%でも>0": pos(robust_cost["期待値"]),
        "隣の設定でも>0": bool(robust_neighbors)
        and all(pos(n["期待値"]) for n in robust_neighbors),
    }


def run_grid(
    make: Callable[[dict], pd.DataFrame],
    grid: Sequence[dict],
    p: Panel,
    brk: Broker,
    years: Sequence[int],
    *,
    slots: int,
    nisa: bool = True,
) -> list[GridRun]:
    """設定ごとに候補の取引を作り、年ごとに運用する。"""
    out = []
    for params in grid:
        cands = make(params).reset_index(drop=True)
        cidx = index_candidates(cands)
        run = GridRun(params)
        for y in years:
            r = simulate_year(cands, cidx, p, brk, y, slots=slots, nisa=nisa)
            if r is not None:
                run.years[y] = r
        out.append(run)
    return out
