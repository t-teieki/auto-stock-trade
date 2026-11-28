"""日足の取得と DB への保存（初回は過去 N 年分、以降は差分だけ）。

差分更新では、DB にある直近数日分（重なり期間）も取り直して値を比べる。
株式分割や配当で過去の値が調整し直されていたら、その銘柄だけ全期間を取り直す。
取得したデータは、保存する前に cleaning.py で補正する（異常値・ゴミデータ・分割の調整漏れ）。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from auto_stock_trade import db
from auto_stock_trade.cleaning import clean_prices
from auto_stock_trade.sources import PriceSource

# 取引所の現地時刻で、この時刻を過ぎたらその日の日足が確定したとみなす
MARKET_CLOSE = {
    "JP": (ZoneInfo("Asia/Tokyo"), time(16, 0)),  # 東証の大引けは 15:30
    "US": (ZoneInfo("America/New_York"), time(16, 30)),  # 米国の取引終了は 16:00
}


def last_complete_date(market: str, now: datetime | None = None) -> date:
    """日足が確定している最新の日付（取引中なら前日）。休場日かどうかは考えない。"""
    tz, cutoff = MARKET_CLOSE[market]
    local = (now or datetime.now(UTC)).astimezone(tz)
    return local.date() if local.time() >= cutoff else local.date() - timedelta(days=1)


@dataclass
class UpdateReport:
    added_rows: int = 0
    initial: list[str] = field(default_factory=list)  # 初めて取得した銘柄
    updated: list[str] = field(default_factory=list)  # 差分を追加した銘柄
    refetched: list[str] = field(default_factory=list)  # 過去の値が変わったので全期間を取り直した
    no_data: list[str] = field(default_factory=list)  # データが取れなかった銘柄
    cleaned: dict[str, list[str]] = field(default_factory=dict)  # 補正した銘柄と補正の内容

    def summary(self) -> str:
        return (
            f"初回取得 {len(self.initial)} / 差分更新 {len(self.updated)} / "
            f"全期間取り直し {len(self.refetched)} / 取得できず {len(self.no_data)} / "
            f"データ補正 {len(self.cleaned)} "
            f"（書き込んだ行数 {self.added_rows}）"
        )


def _changed(new: pd.DataFrame, stored: pd.DataFrame, tolerance: float) -> bool:
    """重なり期間で、新しく取った値と DB の値がずれているか。"""
    m = new.merge(stored, on="date", suffixes=("", "_db"))
    if m.empty:
        return False
    for col in ("close", "adj_close"):
        a, b = m[col].astype(float), m[f"{col}_db"].astype(float)
        rel = ((a - b).abs() / b.abs().where(b != 0)).fillna(0)
        if (rel > tolerance).any():
            return True
    return False


def _clean_all(fetched: pd.DataFrame, report: UpdateReport) -> dict[str, pd.DataFrame]:
    """銘柄ごとに補正する（cleaning.py）。補正が入った銘柄は report.cleaned に記録する。"""
    out = {}
    for t, g in fetched.groupby("ticker"):
        g, notes = clean_prices(g)
        if notes:
            report.cleaned.setdefault(str(t), notes)
        out[str(t)] = g
    return out


def update_prices(
    conn: sqlite3.Connection,
    universe: pd.DataFrame,
    source: PriceSource,
    *,
    now: datetime | None = None,
    years: int = 10,
    overlap_days: int = 10,
    tolerance: float = 1e-3,
) -> UpdateReport:
    """銘柄マスタの全銘柄について、日足を DB に保存する。"""
    report = UpdateReport()
    for market, group in universe.groupby("market"):
        tickers = group["yf_ticker"].tolist()
        limit = last_complete_date(str(market), now).isoformat()
        last = db.last_dates(conn)
        existing = [t for t in tickers if t in last]
        full = [t for t in tickers if t not in last]
        initial = set(full)

        if existing:
            start = min(date.fromisoformat(last[t]) for t in existing) - timedelta(
                days=overlap_days
            )
            fetched = source.fetch(existing, start=start)
            fetched = fetched[fetched["date"] <= limit]
            stored = db.load_prices(conn, existing, start=start.isoformat())
            stored["date"] = stored["date"].dt.strftime("%Y-%m-%d")
            by_ticker = _clean_all(fetched, report)
            stored_by_ticker = dict(tuple(stored.groupby("ticker")))
            for t in existing:
                new = by_ticker.get(t)
                if new is None or new.empty:
                    report.no_data.append(t)
                    db.record_status(conn, t, str(market), "no_data", "差分が取得できなかった")
                    continue
                # 重なり期間の値がずれている、または補正が入った（行の削除や調整で
                # DB と食い違う）ときは、全期間を取り直して入れ替える
                stored_t = stored_by_ticker.get(t, new.iloc[0:0])
                if t in report.cleaned or _changed(new, stored_t, tolerance):
                    full.append(t)
                    continue
                fresh = new[new["date"] > last[t]]
                report.added_rows += db.upsert_prices(conn, fresh)
                report.updated.append(t)
                db.record_status(conn, t, str(market), "ok")

        if full:
            fetched = source.fetch(full, years=years)
            fetched = fetched[fetched["date"] <= limit]
            by_ticker = _clean_all(fetched, report)
            for t in full:
                new = by_ticker.get(t)
                if new is None or new.empty:
                    report.no_data.append(t)
                    db.record_status(conn, t, str(market), "no_data", "全期間が取得できなかった")
                    continue
                report.added_rows += db.replace_prices(conn, t, new)
                if t in initial:
                    report.initial.append(t)
                    db.record_status(conn, t, str(market), "ok")
                else:
                    report.refetched.append(t)
                    db.record_status(
                        conn, t, str(market), "full_refetch", "過去の値が調整されたため取り直した"
                    )
        conn.commit()
    return report
