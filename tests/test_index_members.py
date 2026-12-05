import pandas as pd

from auto_stock_trade.index_members import (
    latest_ticker,
    membership_mask,
    parse_n225,
    parse_sp500,
    rename_steps,
    to_intervals,
)


def test_parse_sp500_reads_first_table_only():
    text = (
        "{| class=x\n! Symbol\n|-\n|{{NyseSymbol|BRK.B}}||Berkshire||0001067983||1839\n"
        "|-\n|{{NasdaqSymbol|AAPL}}||Apple||0000320193||1977\n|}\n"
        "{|\n|-\n|{{NyseSymbol|OLD}}||0000000001\n|}"
    )
    assert parse_sp500(text) == {"BRK-B": "0001067983", "AAPL": "0000320193"}


def test_parse_n225_reads_components_section_only():
    text = (
        "{{tyo2|9999}}\n==Components==\n===Auto===\n* A ({{tyo2|7203}})\n"
        "* B ({{tyo|543A}})\n==Stats==\n{{tyo2|1111}}"
    )
    assert set(parse_n225(text)) == {"7203.T", "543A.T"}


MONTHLY = {
    "2020-01": {"FB": "1", "GOOG": "2", "DEAD": "3"},
    "2020-02": {"META": "1", "GOOG": "2"},
    "2020-03": {"META": "1", "GOOG": "2", "GOOGL": "2"},
}


def test_rename_links_by_cik_but_not_second_share_class():
    assert rename_steps(MONTHLY) == [("2020-02", "1", "FB", "META")]


def test_latest_ticker_handles_round_trip_and_reused_code():
    monthly = {
        "2020-01": {"FISV": "1", "Q": "2"},
        "2020-02": {"FI": "1", "IQV": "2"},
        "2020-03": {"FISV": "1", "IQV": "2", "Q": "9"},
    }
    steps = rename_steps(monthly)
    for m, t in (("2020-01", "FISV"), ("2020-02", "FI"), ("2020-03", "FISV")):
        assert latest_ticker(t, "1", m, steps) == "FISV"
    assert latest_ticker("Q", "2", "2020-01", steps) == "IQV"
    assert latest_ticker("Q", "9", "2020-03", steps) == "Q"  # 別会社が使い回したコード


def test_intervals_and_mask_use_only_members_of_that_month():
    iv = to_intervals("SP500", MONTHLY)
    got = {r.yf_ticker: (r.first_month, r.last_month) for r in iv.itertuples()}
    assert got["META"] == ("2020-01", "2020-03")
    assert got["DEAD"] == ("2020-01", "2020-01")
    assert got["GOOGL"] == ("2020-03", "2020-03")
    df = pd.DataFrame(
        {"ticker": ["DEAD", "DEAD"], "date": pd.to_datetime(["2020-01-15", "2020-02-03"])}
    )
    assert membership_mask(df, iv, "SP500").tolist() == [True, False]
