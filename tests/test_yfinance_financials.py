"""
Step 5b: `yfinance_financials`. yfinance is replaced by a fake; the statement layout (rows = line items, columns = period-end
timestamps, newest first) and `fast_info`/`history` shapes follow yfinance 1.8 as read on 2026-12-16.
"""

from __future__ import annotations

import gzip
import json
import types

import numpy as np
import pandas as pd
import pytest

from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse.yfinance_financials import YFinanceFinancials, dict_to_frame, financial_rows, frame_to_dict

D24, D23 = pd.Timestamp("2024-12-31"), pd.Timestamp("2023-12-31")


def statements():
    bs = pd.DataFrame({D24: [1000.0, 300.0, 400.0, 10.0], D23: [800.0, 250.0, np.nan, 10.0]},
                      index=["Total Assets", "Total Debt", "Stockholders Equity", "Ordinary Shares Number"])
    fin = pd.DataFrame({D24: [50.0, 500.0, 5.0], D23: [40.0, 450.0, np.nan]}, index=["Net Income", "Total Revenue", "Research And Development"])
    cf = pd.DataFrame({D24: [-60.0], D23: [-40.0]}, index=["Capital Expenditure"])
    return bs, fin, cf


def prices():
    idx = pd.date_range("2023-01-31", periods=24, freq="ME")
    return pd.Series(np.linspace(10, 20, 24), index=idx, name="Close")


class FakeTicker:
    calls: list[str] = []
    fail: dict[str, Exception] = {}
    empty: set[str] = set()

    def __init__(self, sym):
        self.sym = sym
        FakeTicker.calls.append(sym)
        if sym in FakeTicker.fail:
            raise FakeTicker.fail[sym]
        bs, fin, cf = (pd.DataFrame() if sym in FakeTicker.empty else x for x in statements())
        self.balance_sheet, self.financials, self.cashflow = bs, fin, cf
        self.fast_info = {"shares": 10.0, "marketCap": 2000.0, "currency": "USD"}

    def history(self, period, interval):
        return pd.DataFrame({"Close": prices()})


@pytest.fixture
def fake(monkeypatch):
    FakeTicker.calls, FakeTicker.fail, FakeTicker.empty = [], {}, set()
    monkeypatch.setattr(YFinanceFinancials, "_yf", lambda self: types.SimpleNamespace(Ticker=FakeTicker))
    monkeypatch.setattr("causaterra.warehouse.spine._RateLimited._throttle", lambda self: None)
    return FakeTicker


UNI = pd.DataFrame({"ticker": ["AAA", "BBB"], "jurisdiction": ["Australia", "Japan"], "company_hint": ["Aaa Ltd", "Bbb KK"]})


def test_serialisation_round_trip_keeps_nan_and_dates():
    bs = statements()[0]
    back = dict_to_frame(json.loads(json.dumps(frame_to_dict(bs))))
    assert list(back.columns) == [D24, D23] and pd.isna(back.loc["Stockholders Equity", D23]) and back.loc["Total Assets", D24] == 1000.0
    assert frame_to_dict(pd.DataFrame()) is None and dict_to_frame(None) is None


def test_financial_rows_hand_computed_values():
    bs, fin, cf = statements()
    close = prices()
    rec = {"meta": {"ticker": "AAA", "jurisdiction": "Australia", "company_hint": "Aaa Ltd"}, "info": {"marketCap": 2000.0, "shares": 7.0, "currency": "USD"},
           "balance_sheet": frame_to_dict(bs), "financials": frame_to_dict(fin), "cashflow": frame_to_dict(cf),
           "close": {"index": [i.isoformat() for i in close.index], "values": list(close.to_numpy())}}
    rows = {r["fiscal_year"]: r for r in financial_rows(rec)}
    a = rows[2024]
    assert a["marketCap"] == 2000.0  # newest year uses the quoted market cap
    assert a["tobins_q"] == pytest.approx((1000 - 400 + 2000) / 1000)
    assert (a["roa"], a["leverage"], a["capex_intensity"], a["rnd_intensity"], a["capEx"]) == (0.05, 0.3, 0.06, 0.005, 60.0)
    b = rows[2023]
    assert b["marketCap"] == pytest.approx(10.0 * close[close.index.year == 2023].iloc[-1])  # year-end price x shares
    assert b["tobins_q"] == pytest.approx((b["marketCap"] + 250) / 800)  # no book equity -> (mcap + debt) / assets
    assert b["rnd_intensity"] is None and a["status"] == "ok"
    ret = close.pct_change().dropna()
    assert a["ann_equity_vol_5y"] == pytest.approx(ret.std() * 12 ** 0.5)
    assert a["ann_equity_vol_yr"] == pytest.approx(ret[ret.index.year == 2024].std() * 12 ** 0.5)


def test_no_statements_row_and_missing_prices():
    rec = {"meta": {"ticker": "X"}, "info": {"marketCap": 5.0}}
    assert financial_rows(rec) == [{"ticker": "X", "jurisdiction": None, "sector": None, "cohort_role": None, "shortName": None, "currency": None,
                                    "fiscal_year": None, "period_end": None, "marketCap": 5.0, "ann_equity_vol_5y": None, "ann_equity_vol_yr": None, "status": "ok_no_statements"}]


def test_fetch_build_saves_raw_and_resumes_without_refetching(tmp_path, fake):
    home = DataHome(tmp_path)
    assert ingest(home, ["yfinance_financials"], universe=UNI, fetch=True)["yfinance_financials"] == "ok"
    panel = pd.read_parquet(home.processed / "yfinance_financials_panel.parquet")
    assert sorted(panel.ticker.unique()) == ["AAA", "BBB"] and len(panel) == 4
    assert panel.loc[panel.ticker == "BBB", "jurisdiction"].iloc[0] == "Japan" and panel.shortName.iloc[0] in ("Aaa Ltd", "Bbb KK")
    assert (panel.groupby("ticker").fiscal_year.apply(lambda s: list(s)) .tolist()) == [[2024, 2023], [2024, 2023]]  # newest first
    n = len(fake.calls)
    ingest(home, ["yfinance_financials"], universe=UNI, fetch=True)
    assert len(fake.calls) == n  # saved tickers are not asked for again


def test_rate_limit_stops_with_saved_tickers_kept_and_other_errors_retry_next_run(tmp_path, fake):
    home = DataHome(tmp_path)
    uni = pd.DataFrame({"ticker": ["AAA", "BAD", "CCC", "DDD"]})
    FakeTicker.fail = {"BAD": ValueError("boom"), "DDD": type("YFRateLimitError", (Exception,), {})("Too Many Requests. Rate limited. Try after a while.")}
    status = ingest(home, ["yfinance_financials"], universe=uni, fetch=True)["yfinance_financials"]
    assert status.startswith("unavailable") and "rate limit" in status and "Too Many" not in status
    raw = home.raw("yfinance_financials")
    assert sorted(p.name for p in raw.glob("*.json.gz")) == ["AAA.json.gz", "CCC.json.gz"]
    assert json.loads((raw / "state.json").read_text())["errors"] == {"BAD": "ValueError"}
    FakeTicker.fail = {}
    FakeTicker.calls = []
    assert ingest(home, ["yfinance_financials"], universe=uni, fetch=True)["yfinance_financials"] == "ok"
    assert sorted(FakeTicker.calls) == ["BAD", "DDD"]  # only the unfinished ones


def test_empty_statements_are_asked_for_again_and_a_universe_is_required(tmp_path, fake):
    home = DataHome(tmp_path)
    FakeTicker.empty = {"AAA"}
    ingest(home, ["yfinance_financials"], universe=UNI[:1], fetch=True)
    panel = pd.read_parquet(home.processed / "yfinance_financials_panel.parquet")
    assert panel.status.tolist() == ["ok_no_statements"]
    FakeTicker.empty, FakeTicker.calls = set(), []
    ingest(home, ["yfinance_financials"], universe=UNI[:1], fetch=True)
    assert FakeTicker.calls == ["AAA"] and pd.read_parquet(home.processed / "yfinance_financials_panel.parquet").status.tolist() == ["ok", "ok"]
    bad = ingest(DataHome(tmp_path / "x"), ["yfinance_financials"], universe=pd.DataFrame({"name": ["a"]}), fetch=True)
    assert bad["yfinance_financials"].startswith("unavailable") and "ticker" in bad["yfinance_financials"]


def test_timezone_aware_price_index_keeps_the_local_year():
    from causaterra.warehouse.yfinance_financials import dict_to_series, series_to_dict

    s = pd.Series([1.0, 2.0, np.nan], index=pd.DatetimeIndex(["2023-12-29", "2024-01-31", "2024-02-29"]).tz_localize("Asia/Tokyo"))
    back = dict_to_series(json.loads(json.dumps(series_to_dict(s))))
    assert list(back.index.year) == [2023, 2024, 2024] and pd.isna(back.iloc[2]) and back.iloc[1] == 2.0
