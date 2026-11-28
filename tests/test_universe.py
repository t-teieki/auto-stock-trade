from auto_stock_trade.universe import load_universe


def test_load_universe_enabled_only():
    df = load_universe()
    assert len(df) > 0
    assert df["enabled"].all()
    assert not df["leveraged"].any()
    assert set(df["market"]) <= {"JP", "US"}


def test_codes_are_kept_as_strings():
    df = load_universe(enabled_only=False)
    jp = df[df["market"] == "JP"]
    # 英字入りのコード（例: 285A）や先頭が 0 のコードが数値に化けていないこと
    assert jp["code"].map(type).eq(str).all()
    assert (jp["yf_ticker"] == jp["code"] + ".T").all()
