"""ポートフォリオ単位のバックテスト（D-23）。

前提（PayPay証券で通知を見て人間が発注する運用を再現する）:
- 判定は毎日の終値で行う
- 約定価格: 日本株は翌営業日の始値、米国株はその日の終値
  （米国株は日本の昼間＝米国の取引時間外に発注するため、直前の終値に近い価格になる想定）
- コスト: 買いは約定価格 ×(1+スプレッド)、売りは ×(1−スプレッド)（D-13）
- 同時に持つのは最大 max_positions 銘柄。1銘柄あたり「資産 ÷ max_positions」を金額指定で買う
  （PayPay証券は1,000円から金額指定で買えるので、端株を許す）
- 相場全体フィルタ: 基準ETF（日本株 1321.T、米国株 SPY）が200日線より上のときだけ新規に買う
- 為替は考えない（米国株はドル建てのリターン）
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from auto_stock_trade.strategies import Position


@dataclass(frozen=True)
class MarketConfig:
    market: str
    spread: float  # 片道のスプレッド
    exec_next_open: bool  # True: 翌営業日の始値で約定 / False: その日の終値で約定
    benchmark: str  # 相場全体フィルタとベンチマークに使う ETF
    min_turnover: float  # 平均売買代金（現地通貨）がこれ未満の銘柄は対象外
    whole_shares: bool = False  # True: 1株単位でしか買えない（False: 金額指定で端株可）
    lot_fx: float = 1.0  # 1株の値段を資金の通貨に直す倍率（米国株を円の資金で買うとき）


MARKETS = {
    "JP": MarketConfig(
        "JP", spread=0.005, exec_next_open=True, benchmark="1321.T", min_turnover=1e8
    ),
    "US": MarketConfig("US", spread=0.007, exec_next_open=False, benchmark="SPY", min_turnover=1e7),
}


@dataclass
class BacktestResult:
    equity: pd.Series  # 日々の資産
    invested: pd.Series  # 日々の投資比率（0〜1）
    trades: pd.DataFrame
    params: dict = field(default_factory=dict)


def _market_filter(ind: pd.DataFrame, benchmark: str) -> pd.Series:
    b = ind[ind["ticker"] == benchmark].set_index("date")
    return (b["close"] > b["sma200"]).fillna(False)


def run_backtest(
    ind: pd.DataFrame,
    strategy,
    cfg: MarketConfig,
    *,
    capital: float = 10_000,
    max_positions: int = 3,
    min_order: float = 1_000,
    min_rows: int = 250,
    excluded: set[str] | None = None,
    start: str | None = None,
    end: str | None = None,
    use_market_filter: bool = True,
    member: pd.Series | None = None,
    stale_days: int | None = None,
) -> BacktestResult:
    """ind: indicators.add_indicators() の戻り値（1つの市場の銘柄だけ）。"""
    excluded = excluded or set()
    ind = ind.copy()
    ind["eligible"] = (
        (ind["rows"] >= min_rows)
        & (ind["turnover20"].fillna(0) >= cfg.min_turnover)
        & ~ind["ticker"].isin(excluded)
    )
    if member is not None:  # その時点で対象だった銘柄だけに絞る（指数の採用銘柄など）
        ind["eligible"] &= member
    ind["is_benchmark"] = ind["ticker"] == cfg.benchmark
    # 基準ETFが200日線より上か（戦略が売りの判定に使えるよう、全行に付けておく）
    ind["market_ok"] = (
        ind["date"]
        .map(_market_filter(ind, cfg.benchmark))
        .eq(True)  # 基準ETFのデータがない日は False
    )
    # 戦略が銘柄をまたいだ計算（順位づけなど）をしたいときの前処理
    if hasattr(strategy, "prepare"):
        ind = strategy.prepare(ind)
    ind["signal"] = strategy.entry_mask(ind).fillna(False)
    ind["score"] = strategy.entry_score(ind)
    mfilter = _market_filter(ind, cfg.benchmark) if use_market_filter else None

    if start:
        ind = ind[ind["date"] >= pd.Timestamp(start)]
    if end:
        ind = ind[ind["date"] <= pd.Timestamp(end)]
    by_date = {d: g.set_index("ticker") for d, g in ind.groupby("date")}
    dates = sorted(by_date)

    cash = capital
    positions: dict[str, Position] = {}
    last_close: dict[str, float] = {}
    last_seen: dict[str, pd.Timestamp] = {}  # 最後に株価があった日
    pending_buys: list[tuple[str, float, float, float]] = []  # (ticker, 金額, 判定日終値, 損切り)
    pending_sells: dict[str, str] = {}  # ticker → 理由
    trades: list[dict] = []
    equity_hist, invested_hist = [], []

    def sell(t: str, px: float, d, reason: str) -> None:
        nonlocal cash
        pos = positions.pop(t)
        proceeds = pos.shares * px * (1 - cfg.spread)
        cash += proceeds
        trades.append(
            {
                "ticker": t,
                "entry_date": pos.entry_date,
                "exit_date": d,
                "cost": pos.cost,
                "exit_price": px * (1 - cfg.spread),
                "ret": px * (1 - cfg.spread) / pos.cost - 1,
                "pnl": proceeds - pos.shares * pos.cost,
                "days": pos.days,
                "reason": reason,
            }
        )

    def buy(t: str, amount: float, px: float, d, signal_close, stop, raw_factor) -> None:
        nonlocal cash
        amount = min(amount, cash)
        unit = px * (1 + cfg.spread)
        if cfg.whole_shares:
            lot = unit * raw_factor * cfg.lot_fx  # 当時の実際の株価での1株の値段
            amount = np.floor(amount / lot + 1e-9) * lot
        if amount <= 0 or amount < min_order:
            return
        positions[t] = Position(t, amount / unit, unit, d, signal_close, stop, peak=px)
        last_seen[t] = d
        cash -= amount

    for d in dates:
        rows = by_date[d]

        # 1. 前日に判定した注文を、今日の始値で約定する（日本株）
        if cfg.exec_next_open:
            for t, reason in list(pending_sells.items()):
                if t in rows.index:
                    sell(t, float(rows.at[t, "open"]), d, reason)
                    del pending_sells[t]
            for t, amount, sc, stop in pending_buys:
                if t in rows.index and t not in positions:
                    px, rf = float(rows.at[t, "open"]), float(rows.at[t, "raw_factor"])
                    buy(t, amount, px, d, sc, stop, rf)
            pending_buys = []

        # 株価が途絶えた銘柄（上場廃止・買収など）は、最後の終値で手放したことにする
        if stale_days is not None:
            for t in list(positions):
                if t not in rows.index and (d - last_seen[t]).days > stale_days:
                    sell(t, last_close.get(t, positions[t].cost), d, "株価が途絶えた")
                    pending_sells.pop(t, None)

        # 2. 終値で保有銘柄を評価し、売りを判定する
        for t, pos in list(positions.items()):
            if t not in rows.index:
                continue
            row = rows.loc[t]
            last_close[t] = float(row["close"])
            last_seen[t] = d
            pos.days += 1
            pos.peak = max(pos.peak, last_close[t])
            if t in pending_sells:
                continue
            reason = strategy.exit_reason(row, pos)
            if reason:
                if cfg.exec_next_open:
                    pending_sells[t] = reason
                else:
                    sell(t, float(row["close"]), d, reason)

        equity = cash + sum(p.shares * last_close.get(t, p.cost) for t, p in positions.items())

        # 3. 買いを判定する
        ok_market = True if mfilter is None else bool(mfilter.get(d, False))
        held = len(positions) - len(pending_sells)
        slots = max_positions - held
        if ok_market and slots > 0:
            cand = rows[rows["signal"] & rows["eligible"] & ~rows.index.isin(list(positions))]
            amount = equity / max_positions
            if cfg.whole_shares:  # 1株も買えない値がさ株は飛ばし、次の候補を選ぶ
                lot = cand["close"] * cand["raw_factor"] * cfg.lot_fx * (1 + cfg.spread)
                cand = cand[lot <= amount]
            cand = cand.sort_values("score", ascending=False).head(slots)
            for t, row in cand.iterrows():
                stop = strategy.stop_price(row)
                if cfg.exec_next_open:
                    pending_buys.append((t, amount, float(row["close"]), stop))
                else:
                    c = float(row["close"])
                    buy(t, amount, c, d, c, stop, float(row["raw_factor"]))
                    last_close[t] = float(row["close"])

        equity = cash + sum(p.shares * last_close.get(t, p.cost) for t, p in positions.items())
        equity_hist.append(equity)
        invested_hist.append(1 - cash / equity if equity > 0 else 0.0)

    # 最終日に残っている銘柄は終値で売ったことにする（成績の集計用）
    if dates:
        for t in list(positions):
            sell(t, last_close.get(t, positions[t].cost), dates[-1], "期間終了")

    return BacktestResult(
        equity=pd.Series(equity_hist, index=pd.DatetimeIndex(dates), name="equity"),
        invested=pd.Series(invested_hist, index=pd.DatetimeIndex(dates), name="invested"),
        trades=pd.DataFrame(trades),
        params={"max_positions": max_positions, "capital": capital, "spread": cfg.spread},
    )


def max_drawdown(equity: pd.Series) -> float:
    """最大ドローダウン（資産のピークからの最大下落率。負の値）。"""
    if equity.empty:
        return 0.0
    return float((equity / equity.cummax() - 1).min())


def cagr(equity: pd.Series) -> float:
    """年率リターン。"""
    if len(equity) < 2 or equity.iloc[0] <= 0:
        return 0.0
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    if years <= 0:
        return 0.0
    return float((equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1)


def summarize(result: BacktestResult) -> dict:
    """成績の要約。"""
    eq, tr = result.equity, result.trades
    daily = eq.pct_change().dropna()
    out = {
        "期間": f"{eq.index[0]:%Y-%m-%d}〜{eq.index[-1]:%Y-%m-%d}" if len(eq) else "-",
        "最終資産": float(eq.iloc[-1]) if len(eq) else 0.0,
        "トータル": float(eq.iloc[-1] / eq.iloc[0] - 1) if len(eq) else 0.0,
        "年率": cagr(eq),
        "最大DD": max_drawdown(eq),
        "シャープ": float(daily.mean() / daily.std() * np.sqrt(252)) if daily.std() > 0 else 0.0,
        "投資比率": float(result.invested.mean()) if len(result.invested) else 0.0,
        "取引数": len(tr),
    }
    if len(tr):
        wins, losses = tr[tr["ret"] > 0], tr[tr["ret"] <= 0]
        gross_loss = -losses["pnl"].sum()
        out |= {
            "勝率": float((tr["ret"] > 0).mean()),
            "平均リターン": float(tr["ret"].mean()),  # = 1取引あたりの期待値（コスト込み）
            "平均利益": float(wins["ret"].mean()) if len(wins) else 0.0,
            "平均損失": float(losses["ret"].mean()) if len(losses) else 0.0,
            "PF": float(wins["pnl"].sum() / gross_loss) if gross_loss > 0 else float("inf"),
            "平均保有日数": float(tr["days"].mean()),
        }
    return out


def benchmark_equity(ind: pd.DataFrame, ticker: str, start=None, end=None) -> pd.Series:
    """ETF を買って持ち続けた場合の資産推移（最初を1とする）。"""
    s = ind[ind["ticker"] == ticker].set_index("date")["adj_close"]
    if start:
        s = s[s.index >= pd.Timestamp(start)]
    if end:
        s = s[s.index <= pd.Timestamp(end)]
    return s / s.iloc[0]


def universe_equal_weight(ind: pd.DataFrame, start=None, end=None) -> pd.Series:
    """銘柄マスタの全銘柄に均等に投資し続けた場合の資産推移（毎日リバランス）。

    銘柄マスタは「今 PayPay証券で買える銘柄」なので、過去に上場廃止になった銘柄が
    含まれない（生存者バイアス）。戦略の成績はこの比較対象と比べて評価する。
    """
    df = ind[["date", "ticker", "adj_close"]].sort_values(["ticker", "date"])
    df["r"] = df.groupby("ticker")["adj_close"].pct_change(fill_method=None)
    daily = df.groupby("date")["r"].mean().fillna(0).clip(-0.2, 0.2)
    if start:
        daily = daily[daily.index >= pd.Timestamp(start)]
    if end:
        daily = daily[daily.index <= pd.Timestamp(end)]
    return (1 + daily).cumprod()


def blend_equity(
    curves: dict[str, pd.Series], weights: dict[str, float], cost: float = 0.0
) -> pd.Series:
    """複数の資産推移を、決めた比率で組み合わせた資産推移（最初を1とする）。

    毎月の最初の日に比率を戻す（リバランス）。動かした金額に片道 cost をかける。
    市場ごとに休日が違うので、データのない日は前の日の値を使う。
    """
    df = pd.concat(curves, axis=1).sort_index().ffill().dropna()
    rets = df.pct_change().fillna(0.0)
    w = pd.Series(weights, dtype=float)
    w = w / w.sum()
    values = w.copy()
    out = []
    prev_month = None
    for d, r in rets.iterrows():
        values = values * (1 + r[values.index])
        month = (d.year, d.month)
        if prev_month is not None and month != prev_month:
            total = values.sum()
            target = w * total
            moved = (target - values).abs().sum() / 2
            total -= moved * cost * 2  # 売る側と買う側の両方にスプレッドがかかる
            values = w * total
        prev_month = month
        out.append(values.sum())
    return pd.Series(out, index=df.index, name="equity")
