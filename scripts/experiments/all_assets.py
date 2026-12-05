"""対象を広げ（日米の個別株・ETF・投資信託）、保有期間も「おまかせ」にしたらどうなるかの検証。

    uv run python scripts/experiments/all_assets.py

2つの銘柄群で、毎年「その時点までの成績（シャープレシオ）がいちばん良かった設定」を選び、
翌年に使う（ウォークフォワード）。選ぶ設定には、保有期間・選び方・銘柄数を含む。
- E1 全部入り: 当時の S&P500・日経225 採用銘柄 + 資産クラス（2017年末〜、成績は2021年〜）
- E2 資産クラスだけ: 株・債券・金・REIT など（2006年〜、成績は2011年〜）
  日本の投資信託は長期のデータが手に入りにくいため、同じ資産の米国 ETF を円に直して代わりに使う

合格基準（結果を見る前に決めた。2026-11-30）。比べる相手は全世界株（VT、円換算）の保有:
 基準R（リターン）: 前半・後半の両方で、税引後の年率が全世界株を上回る
 基準S（効率）    : 前半・後半の両方で、シャープレシオが全世界株を上回り、
                    かつ通しの最大ドローダウンが全世界株の2/3以下
どちらも満たさなければ「おまかせにしても全世界株の保有に勝てない」と判断する。

前提: 月末の終値で判定し、翌月の最初の営業日の終値で約定。配当込み・円換算。
片道コストは日本株0.1%、米国個別株0.92%（PayPay、D-29）、資産クラス0.1%（投資信託を想定）。
税は売却益の20.315%（年単位で損益通算、損失は3年繰越）。最後に全部売った場合の税も引く。
"""

from __future__ import annotations

import itertools
import sys
from datetime import date

import numpy as np
import pandas as pd

from auto_stock_trade import PROJECT_ROOT, db
from auto_stock_trade.config import db_path
from auto_stock_trade.index_members import load_members, membership_mask
from auto_stock_trade.sources import YFinanceSource

ASSETS = {
    "SPY": "米国株",
    "EWJ": "日本株",
    "EFA": "先進国株（米国以外）",
    "EEM": "新興国株",
    "IYR": "米国REIT",
    "GLD": "金",
    "IEF": "米国債7-10年",
    "TLT": "米国債20年超",
    "DBC": "商品",
}
BENCH = "VT"
FX = "JPY=X"
END = "2026-11-27"
TAX = 0.20315
REUSED = {"PARA"}
ASSET_DB = db_path().parent / "assets.db"


def load_assets() -> tuple[pd.DataFrame, pd.Series]:
    """資産クラスの配当込み価格（円）とドル円。列はティッカー、行は日付。"""
    conn = db.connect(ASSET_DB)
    want = [*ASSETS, BENCH, FX]
    if set(want) - set(db.last_dates(conn)):
        got = YFinanceSource().fetch(want, start=date(2005, 1, 1))
        for t, g in got.groupby("ticker"):
            db.replace_prices(conn, str(t), g)
        conn.commit()
    px = db.load_prices(conn, want)
    conn.close()
    wide = px.pivot(index="date", columns="ticker", values="adj_close")
    fx = wide.pop(FX).ffill()
    # 為替データの異常値（1日で5%超動いて戻る）を除く
    med = fx.rolling(5, center=True, min_periods=1).median()
    fx = fx.where((fx / med - 1).abs() < 0.05, med)
    return wide.ffill().mul(fx, axis=0).loc[:END], fx.loc[:END]


def load_stocks(fx: pd.Series) -> tuple[pd.DataFrame, pd.DataFrame, pd.Series]:
    """個別株の配当込み価格（円）、その月に指数採用だったか、片道コスト。"""
    mem = load_members()
    names = sorted(set(mem["yf_ticker"]) - REUSED)
    frames = []
    for path in (db_path(), db_path().parent / "research.db"):
        conn = db.connect(path)
        frames.append(db.load_prices(conn, names))
        conn.close()
    px = pd.concat(frames, ignore_index=True)
    px = px[px["date"] <= END].reset_index(drop=True)
    px = px[px.groupby("ticker")["date"].transform("size") >= 250].reset_index(drop=True)
    px["member"] = membership_mask(px, mem, "SP500") | membership_mask(px, mem, "N225")
    wide = px.pivot(index="date", columns="ticker", values="adj_close")
    member = px.pivot(index="date", columns="ticker", values="member").fillna(False).astype(bool)
    us = [c for c in wide.columns if not c.endswith(".T")]
    wide[us] = wide[us].mul(fx.reindex(wide.index, method="ffill"), axis=0)
    cost = pd.Series(0.001, index=wide.columns)
    cost[us] = 0.007 + 0.35 / 159.4
    return wide, member, cost


def month_grid(d: pd.DatetimeIndex) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    """(判定日 = 月末の営業日, 約定日 = 翌月の最初の営業日)。d は売買できる日。"""
    s = pd.Series(d, index=d)
    per = d.to_period("M")
    last, first = s.groupby(per).max(), s.groupby(per).min()
    last = last.iloc[:-1]
    return pd.DatetimeIndex(last.values), pd.DatetimeIndex(first.iloc[1:].values)


def simulate(targets: list, px: np.ndarray, cost: np.ndarray, years: np.ndarray, tax: bool):
    """targets[t] は約定日 t の目標比率（None なら何もしない）。資産の推移を返す。

    戻り値の最後は、全部売って税を払った後の値（tax=True のとき）。
    """
    n = px.shape[1]
    cash, units, basis = 1.0, np.zeros(n), np.zeros(n)
    gain, carry, eq = 0.0, [0.0, 0.0, 0.0], []

    def settle() -> float:
        """1年分の損益を締めて、払う税額を返す。損失は3年繰り越す。"""
        nonlocal gain, carry
        g = gain
        gain = 0.0
        if g < 0:
            carry = [*carry[1:], -g]
            return 0.0
        for i in range(3):
            use = min(g, carry[i])
            carry[i] -= use
            g -= use
        carry = [*carry[1:], 0.0]
        return TAX * g if tax else 0.0

    def sell(i: int, amount: float) -> None:
        nonlocal cash, gain
        cur = units[i] * px[t, i]
        frac = min(amount / cur, 1.0)
        got = cur * frac * (1 - cost[i])
        gain += got - basis[i] * frac
        cash += got
        units[i] *= 1 - frac
        basis[i] *= 1 - frac

    for t in range(len(px)):
        if t and years[t] != years[t - 1]:
            cash -= settle()
        held = units > 0
        eq.append(cash + float((units[held] * px[t, held]).sum()))
        w = targets[t]
        if w is None:
            continue
        cur = np.where(units > 0, units * np.nan_to_num(px[t]), 0.0)
        want = w * eq[-1]
        for i in np.flatnonzero((cur > 0) & (want < cur - 1e-12)):
            sell(i, cur[i] - want[i])
        buy = np.where(want > cur, want - cur, 0.0)
        need = float((buy / (1 - cost)).sum())
        scale = min(1.0, max(cash, 0.0) / need) if need > 0 else 0.0
        for i in np.flatnonzero(buy > 0):
            pay = buy[i] / (1 - cost[i]) * scale
            units[i] += pay * (1 - cost[i]) / px[t, i]
            basis[i] += pay
            cash -= pay
    final = eq[-1]
    if tax:
        t = len(px) - 1
        for i in np.flatnonzero(units > 0):
            sell(i, np.inf)
        final = cash - settle()
    return np.array(eq), final


def stats(eq: np.ndarray) -> dict:
    r = eq[1:] / eq[:-1] - 1
    yrs = len(r) / 12
    peak = np.maximum.accumulate(eq)
    sd = r.std()
    return {
        "cagr": (eq[-1] / eq[0]) ** (1 / yrs) - 1,
        "dd": float((eq / peak - 1).min()),
        "sharpe": r.mean() / sd * 12**0.5 if sd > 0 else 0.0,
    }


def boot_ci(ex: np.ndarray, n: int = 5000, block: int = 6) -> tuple[float, float]:
    """月次の超過リターン（対数）の年率換算の95%区間（6か月ブロックのブートストラップ）。"""
    rng = np.random.default_rng(0)
    k = int(np.ceil(len(ex) / block))
    st = rng.integers(0, len(ex), (n, k))
    idx = (st[:, :, None] + np.arange(block)) % len(ex)
    m = ex[idx.reshape(n, -1)[:, : len(ex)]].mean(axis=1) * 12
    return float(np.quantile(m, 0.025)), float(np.quantile(m, 0.975))


def scores(wide: pd.DataFrame) -> dict[str, pd.DataFrame]:
    r = wide.pct_change(fill_method=None)
    vol = r.rolling(126, min_periods=100).std()
    m6 = wide / wide.shift(126) - 1
    return {
        "3か月上昇": wide / wide.shift(63) - 1,
        "6か月上昇": m6,
        "12-1か月上昇": wide.shift(21) / wide.shift(252) - 1,
        "6か月上昇/値動き": m6 / vol,
        "値動きが小さい": -vol,
        "直近1か月下落": -(wide / wide.shift(21) - 1),
    }


def build_configs(sc, elig, sig_days, n_exec, ns, holds, cash_filter) -> dict[str, list]:
    """設定ごとの目標比率。targets[t] は約定日 t 用で、その前の判定日の値だけで決める。"""
    out = {}
    trend = sc["12-1か月上昇"]
    for (name, s), n, h, cf in itertools.product(sc.items(), ns, holds, cash_filter):
        tg: list = [None] * n_exec
        for t in range(0, n_exec, h):
            d = sig_days[t]
            v = s.loc[d].where(elig.loc[d])
            v = v.dropna()
            w = np.zeros(s.shape[1])
            top = v.nlargest(n)
            if cf:  # 12か月の上昇率がマイナスのものは買わず、現金にする
                top = top[trend.loc[d, top.index] > 0]
            w[s.columns.get_indexer(top.index)] = 1 / n
            tg[t] = w
        out[f"{name} 上位{n} {h}か月ごと{' 現金退避' if cf else ''}"] = tg
    return out


def last_target(tg: list, t: int):
    while t >= 0 and tg[t] is None:
        t -= 1
    return tg[t] if t >= 0 else None


def walk_forward(configs, curves, years, start_year, metric):
    """毎年1月に、それまでの成績で設定を選ぶ。(つなげた目標比率, 年→選んだ設定) を返す。"""
    n = len(years)
    first = int(np.argmax(years >= start_year))
    stitched: list = [None] * n
    chosen = {}
    cur = None
    for t in range(first, n):
        if t == first or years[t] != years[t - 1]:
            cur_new = max(configs, key=lambda k: metric(curves[k][:t]))
            switched = cur_new != cur
            cur = cur_new
            chosen[int(years[t])] = cur
            if switched:
                stitched[t] = last_target(configs[cur], t)
                continue
        stitched[t] = configs[cur][t]
    return stitched[first:], chosen, first


def pct(x: float) -> str:
    return f"{x:+.1%}"


def after_tax(final: float, n: int) -> float:
    return final ** (12 / (n - 1)) - 1


def experiment(title, wide, elig, cost, bench, sig, exe, ns, holds, cf, start_year, mid_year, st):
    """1つの銘柄群について、全設定の成績とウォークフォワードの成績を出す。"""
    px = wide.reindex(exe).to_numpy()
    years = exe.year.to_numpy()
    c = cost.reindex(wide.columns).to_numpy()
    configs = build_configs(scores(wide), elig, sig, len(exe), ns, holds, cf)
    for name, weights in st.items():  # 比率を固定した分散投資も候補に入れる（毎年戻す）
        w = np.array([weights.get(a, 0.0) for a in wide.columns])
        configs[name] = [w if t % 12 == 0 else None for t in range(len(exe))]
    curves = {k: simulate(tg, px, c, years, False)[0] for k, tg in configs.items()}
    bpx = bench.reindex(exe, method="ffill").to_numpy()[:, None]
    out = [f"## {title}", "", f"- 候補の設定: {len(configs)} 通り", ""]

    def sharpe(eq):
        return stats(eq)["sharpe"]

    def growth(eq):
        return stats(eq)["cagr"]

    rows, verdict = [], {}
    for label, metric in (
        ("おまかせ（シャープで選ぶ・主判定）", sharpe),
        ("おまかせ（年率で選ぶ）", growth),
    ):
        tg, chosen, f = walk_forward(configs, curves, years, start_year, metric)
        eq, _ = simulate(tg, px[f:], c, years[f:], False)
        eqt, fin = simulate(tg, px[f:], c, years[f:], True)
        rows.append((label, eq, eqt, fin))
        if metric is sharpe:
            main_eq = eq
            verdict["tg"], verdict["chosen"] = tg, chosen
    nb = len(px) - f
    hold = [np.array([1.0])] + [None] * (nb - 1)
    beq, _ = simulate(hold, bpx[f:], np.array([0.001]), years[f:], False)
    beqt, bfin = simulate(hold, bpx[f:], np.array([0.001]), years[f:], True)
    rows.append(("全世界株（VT）保有", beq, beqt, bfin))
    for name in st:
        tg = [configs[name][0] if t == 0 else configs[name][t + f] for t in range(nb)]
        eq, _ = simulate(tg, px[f:], c, years[f:], False)
        eqt, fin = simulate(tg, px[f:], c, years[f:], True)
        rows.append((f"固定: {name}", eq, eqt, fin))
    # 後知恵: 全期間を見てから選んだ「いちばん良かった設定」（実際には選べない）
    oos = {k: v[f:] / v[f] for k, v in curves.items()}
    best = max(oos, key=lambda k: oos[k][-1])
    rows.append((f"（参考）後から見て最良: {best}", oos[best], None, None))

    h = int(np.argmax(years[f:] >= mid_year))
    table = []
    for label, eq, _, fin in rows:
        a, b1, b2 = stats(eq), stats(eq[: h + 1]), stats(eq[h:])
        table.append(
            {
                "方法": label,
                "年率": pct(a["cagr"]),
                "税引後": pct(after_tax(fin, nb)) if fin else "",
                "最大DD": pct(a["dd"]),
                "シャープ": f"{a['sharpe']:.2f}",
                "前半 年率": pct(b1["cagr"]),
                "前半 シャープ": f"{b1['sharpe']:.2f}",
                "後半 年率": pct(b2["cagr"]),
                "後半 シャープ": f"{b2['sharpe']:.2f}",
            }
        )
    out += [f"### 成績（{exe[f]:%Y-%m}〜{exe[-1]:%Y-%m}、前半は{mid_year - 1}年まで）", ""]
    out += [pd.DataFrame(table).to_markdown(index=False), ""]

    # 判定。基準R は前半・後半それぞれを、その期間だけ運用して最後に売った税引後で比べる
    def half_after_tax(tg, prices, costs, yr, a, b):
        sub = list(tg[a:b])
        sub[0] = last_target(tg, a)
        _, fin = simulate(sub, prices[a:b], costs, yr[a:b], True)
        return after_tax(fin, b - a)

    yo = years[f:]
    tg = verdict["tg"]
    r1 = half_after_tax(tg, px[f:], c, yo, 0, h + 1)
    r2 = half_after_tax(tg, px[f:], c, yo, h, nb)
    b1 = half_after_tax(hold, bpx[f:], np.array([0.001]), yo, 0, h + 1)
    b2 = half_after_tax(hold, bpx[f:], np.array([0.001]), yo, h, nb)
    s1, s2 = stats(main_eq[: h + 1])["sharpe"], stats(main_eq[h:])["sharpe"]
    t1, t2 = stats(beq[: h + 1])["sharpe"], stats(beq[h:])["sharpe"]
    d, bd = stats(main_eq)["dd"], stats(beq)["dd"]
    ok_r = r1 > b1 and r2 > b2
    ok_s = s1 > t1 and s2 > t2 and abs(d) <= abs(bd) * 2 / 3
    ex = np.diff(np.log(main_eq)) - np.diff(np.log(beq))
    lo, hi = boot_ci(ex)
    share = np.mean([v[-1] > beq[-1] / beq[0] for v in oos.values()])
    out += [
        "### 判定",
        "",
        f"- 基準R（税引後の年率）: 前半 {pct(r1)} 対 {pct(b1)}、後半 {pct(r2)} 対 {pct(b2)} → "
        f"**{'合格' if ok_r else '不合格'}**",
        f"- 基準S（効率）: シャープ 前半 {s1:.2f} 対 {t1:.2f}、後半 {s2:.2f} 対 {t2:.2f}、"
        f"最大DD {pct(d)} 対 {pct(bd)}（2/3以下が条件）→ **{'合格' if ok_s else '不合格'}**",
        f"- 全世界株との差（年率、税引前）: 平均 {pct(ex.mean() * 12)}、"
        f"95%区間 {pct(lo)}〜{pct(hi)}",
        f"- 全{len(oos)}設定のうち、全世界株の年率（税引前）を上回ったもの: {share:.0%}",
        "- 選ばれた設定: " + " / ".join(f"{y} {k}" for y, k in verdict["chosen"].items()),
        "",
    ]
    return out


def main() -> int:
    assets, fx = load_assets()
    print("資産クラス", assets.notna().idxmax().dt.strftime("%Y-%m").to_dict(), flush=True)
    names = list(ASSETS)
    static = {
        "全資産 均等": {a: 1 / len(names) for a in names},
        "株60%・債券40%": {"SPY": 0.3, "EFA": 0.15, "EEM": 0.05, "EWJ": 0.1, "IEF": 0.4},
        "株50%・債券30%・金20%": {"SPY": 0.25, "EFA": 0.15, "EWJ": 0.1, "IEF": 0.3, "GLD": 0.2},
    }

    a = assets[names].loc["2006-02-10":]
    sig, exe = month_grid(a.index)
    ok = exe >= a.index[0] + pd.Timedelta(days=400)  # 12か月の上昇率が計算できてから始める
    e2 = experiment(
        "E2 資産クラスだけ",
        a,
        a.notna(),
        pd.Series(0.001, index=names),
        assets[BENCH],
        sig[ok],
        exe[ok],
        ns=[1, 3, 5],
        holds=[1, 3, 6, 12],
        cf=[False, True],
        start_year=2011,
        mid_year=2019,
        st=static,
    )
    print("\n".join(e2), flush=True)

    stocks, member, cost = load_stocks(fx)
    jp = [c for c in stocks.columns if c.endswith(".T")]
    live = stocks.notna()
    # 日米の両方で取引のある日だけを判定日・約定日に使う
    both = (live[jp].mean(axis=1) > 0.3) & (live.drop(columns=jp).mean(axis=1) > 0.3)
    asset_part = assets[names].reindex(stocks.index, method="ffill")
    wide = pd.concat([stocks, asset_part], axis=1)
    fresh = wide.notna().rolling(10, min_periods=1).max().astype(bool)
    wide = wide.ffill()
    elig = pd.concat([member, asset_part.notna()], axis=1)
    elig = elig.where(wide.notna(), False)
    # 採用の判定は株価のある直近の日のものを使う（市場ごとに休日が違うため）
    elig = elig.rolling(5, min_periods=1).max().astype(bool) & fresh
    sig, exe = month_grid(wide.index[both])
    ok = exe >= wide.index[0] + pd.Timedelta(days=400)
    e1 = experiment(
        "E1 全部入り（当時の指数採用銘柄＋資産クラス）",
        wide,
        elig,
        pd.concat([cost, pd.Series(0.001, index=names)]),
        assets[BENCH],
        sig[ok],
        exe[ok],
        ns=[5, 10, 20],
        holds=[1, 3, 6, 12],
        cf=[False, True],
        start_year=2021,
        mid_year=2024,
        st=static,
    )
    print("\n".join(e1), flush=True)

    head = [
        f"# 対象を広げ、保有期間をおまかせにした検証（{date.today():%Y-%m-%d}）",
        "",
        "- 合格基準は結果を見る前に決めた（`scripts/experiments/all_assets.py` の冒頭）",
        "- 毎年1月に、それまでの成績が最良だった設定を選び、その年に使う（ウォークフォワード）",
        "- 円換算・配当込み。片道コストは日本株0.1%、米国個別株0.92%、資産クラス0.1%",
        "- 最大DD は月次の値（日次より小さく出る）。税引後は最後に全部売った場合",
        "- 投資信託は長期データがないため、同じ資産の米国 ETF を円に直して代わりに使った",
        "- 資産クラスの選び方（金など）には、後から見て良かったものを選んだ偏りが少し残る",
        "",
    ]
    path = PROJECT_ROOT / "docs" / "backtests" / f"{date.today():%Y-%m-%d}_all-assets.md"
    path.write_text("\n".join(head + e1 + e2), encoding="utf-8")
    print(f"レポート: {path.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
