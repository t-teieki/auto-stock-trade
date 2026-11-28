import numpy as np
import pandas as pd

from auto_stock_trade.cleaning import clean_prices, remove_spikes, trim_leading_junk


def frame(closes, volume=1000, split=None) -> pd.DataFrame:
    closes = np.asarray(closes, dtype=float)
    dates = pd.bdate_range("2026-01-05", periods=len(closes)).strftime("%Y-%m-%d")
    vol = np.broadcast_to(np.asarray(volume, dtype=float), closes.shape).copy()
    df = pd.DataFrame(
        {
            "ticker": "X",
            "date": dates,
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "adj_close": closes,
            "volume": vol,
            "dividend": 0.0,
            "split": 0.0,
        }
    )
    for i, f in (split or {}).items():
        df.loc[i, "split"] = f
    return df


def test_spike_with_fake_split_is_removed():
    # 1321.T の例: 存在しない 1:100 分割が記録され、2日間だけ 1/100 になった
    df = frame([718, 710, 7.28, 7.35, 729, 719], split={2: 100.0})
    out, notes = clean_prices(df)
    assert out["close"].tolist() == [718, 710, 729, 719]
    assert len(notes) == 1 and "異常値を削除" in notes[0]


def test_leading_junk_is_trimmed():
    # 7564.T の例: 先頭に出来高0・一定値のゴミが続き、本来の値で始まる
    df = frame([286.25] * 5 + [3610, 3615, 3530], volume=[0] * 5 + [500, 400, 300])
    out, notes = trim_leading_junk(df)
    assert out["close"].tolist() == [3610, 3615, 3530]
    assert "5行" in notes[0]


def test_misaligned_split_is_repaired():
    # 8227.T の例: 2/18 に 1/3 になったが分割の記録は翌日で、それより前が未調整
    df = frame([11030, 11040, 3713, 3628, 3537, 3531, 3500, 3520], split={3: 3.0})
    out, notes = clean_prices(df)
    assert out["close"].round(2).tolist()[:3] == [3676.67, 3680.0, 3713]
    assert out["volume"].tolist()[:3] == [3000, 3000, 1000]
    assert "分割の調整漏れを補正" in notes[0]


def test_clean_data_is_unchanged():
    rng = np.random.default_rng(1)
    closes = 1000 * np.cumprod(1 + rng.normal(0, 0.02, 300))
    df = frame(closes, split={150: 2.0})  # 正しく調整済み（段差なし）の分割記録
    out, notes = clean_prices(df)
    assert notes == []
    pd.testing.assert_frame_equal(out, df)


def test_real_crash_is_not_a_spike():
    # -70% のあと戻らない（実際の暴落）は削除しない
    out, notes = remove_spikes(frame([100, 100, 30, 31, 29, 30, 32, 31]))
    assert notes == []
    assert len(out) == 8


def test_spinoff_factor_is_ignored():
    # IBM 2021-11 の例: スピンオフが分割比率 1.046 として記録される。
    # 4.4% 下がった日があっても、分割の補正はしない
    df = frame([140, 141, 134.8, 135, 136, 135, 137, 138], split={2: 1.046})
    out, notes = clean_prices(df)
    assert notes == []
    assert out["close"].tolist() == df["close"].tolist()
