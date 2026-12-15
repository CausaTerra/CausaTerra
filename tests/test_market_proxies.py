"""
`add_market_proxies` (ported from SP10 script 12; checked against its output at zero difference on 5,857 firm-years,
see the development record) and the `us_treasury_10y` rate source (network mocked).
"""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

from causaterra.packs.carbon_accounting import add_market_proxies
from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse import http as wh_http
from causaterra.warehouse.fred_rates import NOTICE, annual_rates

RF = {2019: 0.02, 2020: 0.01, 2021: 0.03, 2022: 0.04}


def panel(**over):
    rows = {"ticker": ["A"] * 4, "year": [2019, 2020, 2021, 2022], "netIncome": [10.0, 12.0, 15.0, 21.0], "marketCap": [100.0, 100.0, 100.0, 100.0],
            "tobins_q": [1.0, 1.1, 1.2, 1.3], "ann_equity_vol_5y": [0.3, 0.3, 0.4, 0.4], "totalDebt": [50.0, 50.0, 60.0, 60.0],
            "roa": [0.05, 0.07, 0.04, 0.06], **over}
    return pd.DataFrame(rows)


def test_earnings_yield_and_leads_by_hand():
    out = add_market_proxies(panel(), RF).set_index("year")
    assert out.loc[2019, "Rf_t"] == 0.02 and out.loc[2019, "CoE_EP_proxy"] == pytest.approx(0.10 - 0.02)
    assert out.loc[2019, "CoE_EP_proxy_t1"] == pytest.approx(0.12 - 0.01)  # the next year's value
    assert out.loc[2020, "TobinsQ_t1"] == 1.2 and out.loc[2020, "EqVol_t1"] == 0.4
    assert pd.isna(out.loc[2022, "CoE_EP_proxy_t1"])  # no t+1 row


def test_easton_needs_two_later_consecutive_years_with_growth():
    out = add_market_proxies(panel(), RF).set_index("year")
    assert out.loc[2019, "CoE_Easton_t1"] == pytest.approx(np.sqrt((15.0 - 12.0) / 100.0) - 0.02)
    assert out.loc[2020, "CoE_Easton_t1"] == pytest.approx(np.sqrt((21.0 - 15.0) / 100.0) - 0.01)
    assert out["CoE_Easton_t1"].isna().tolist() == [False, False, True, True]
    shrinking = add_market_proxies(panel(netIncome=[10.0, 15.0, 12.0, 21.0]), RF).set_index("year")
    assert pd.isna(shrinking.loc[2019, "CoE_Easton_t1"])  # NI_{t+2} < NI_{t+1}
    gap = add_market_proxies(panel().drop(index=2), RF).set_index("year")
    assert pd.isna(gap.loc[2019, "CoE_Easton_t1"]) and gap.loc[2019, "CoE_EP_proxy_t1"] == pytest.approx(0.12 - 0.01)  # t+2 is missing; t+1 is there
    assert pd.isna(gap.loc[2020, "CoE_EP_proxy_t1"])  # 2021 is missing, so 2022 is not the next year


def test_merton_distance_to_default_and_spread_by_hand():
    out = add_market_proxies(panel(), RF).set_index("year")
    e, f, sig_e, r = 100.0, 50.0, 0.3, 0.02
    sig_v = e / (e + f) * sig_e + f / (e + f) * (0.05 + 0.25 * sig_e)
    dd = (np.log((e + f) / f) + (r - 0.5 * sig_v**2)) / sig_v
    assert out.loc[2020, "Merton_DD_t1"] != out.loc[2019, "Merton_DD"]  # the lead is the next year's, not this year's
    assert out.loc[2019, "Merton_DD"] == pytest.approx(dd)
    assert out.loc[2019, "Spread_edf_bps"] == pytest.approx(-np.log(1 - 0.45 * norm.cdf(-dd)) * 1e4)
    no_debt = add_market_proxies(panel(totalDebt=[0.0] * 4), RF)
    assert no_debt["Merton_DD"].isna().all()


def test_a_year_without_a_rate_stays_missing_and_nothing_is_filled_in():
    out = add_market_proxies(panel(), {2019: 0.02, 2020: 0.01}).set_index("year")  # no 2021 or 2022
    assert pd.isna(out.loc[2021, "Rf_t"]) and pd.isna(out.loc[2021, "CoE_EP_proxy"]) and pd.isna(out.loc[2021, "Merton_DD"])
    assert out.loc[2019, "CoE_EP_proxy"] == pytest.approx(0.08)


def test_roa_dispersion_and_leverage_fallback_and_missing_columns():
    out = add_market_proxies(panel(), RF).set_index("year")
    assert pd.isna(out.loc[2019, "Disp_roa_vol"]) and out.loc[2020, "Disp_roa_vol"] == pytest.approx(np.std([0.05, 0.07], ddof=1))
    assert out.loc[2021, "Disp_roa_vol"] == pytest.approx(np.std([0.05, 0.07, 0.04], ddof=1))
    p = panel().drop(columns=["totalDebt"])
    p["leverage"], p["totalAssets"] = 0.5, 100.0  # debt = leverage x assets = 50
    assert add_market_proxies(p, RF)["Merton_DD"].iloc[0] == pytest.approx(out.loc[2019, "Merton_DD"])
    bare = add_market_proxies(panel()[["ticker", "year", "marketCap"]], RF)
    assert bare["CoE_EP_proxy"].isna().all() and bare["TobinsQ_t1"].isna().all() and bare["Disp_roa_vol"].isna().all()


def test_rows_are_sorted_deduplicated_per_unit_and_the_input_is_unchanged():
    p = pd.concat([panel(), panel().assign(ticker="B", netIncome=1.0)]).sample(frac=1, random_state=1)
    before = p.copy()
    out = add_market_proxies(pd.concat([p, p.iloc[:1]]), RF)
    assert len(out) == 8 and out[["ticker", "year"]].values.tolist() == sorted(out[["ticker", "year"]].values.tolist())
    b = out[out.ticker == "B"].set_index("year")
    assert b.loc[2019, "CoE_EP_proxy"] == pytest.approx(1.0 / 100.0 - 0.02) and b.loc[2020, "CoE_EP_proxy"] == pytest.approx(1.0 / 100.0 - 0.01)
    assert p.equals(before) and "Rf_t" not in p.columns


# ----------------------------------------------------------------------------- rate source
OBS = [{"date": "2019-01-02", "value": "2.0"}, {"date": "2019-01-03", "value": "."}, {"date": "2019-12-31", "value": "4.0"},
       {"date": "2020-06-01", "value": "1.0"}, {"date": "bad", "value": "9"}]


def test_annual_rates_averages_in_decimal_skips_missing_days():
    a = annual_rates(OBS).set_index("year")
    assert a.loc[2019, "rf_10y"] == pytest.approx(0.03) and a.loc[2019, "n_obs"] == 2 and a.loc[2019, "last_obs_date"] == "2019-12-31"
    assert a.loc[2020, "rf_10y"] == pytest.approx(0.01) and list(a.index) == [2019, 2020]
    assert annual_rates([{"date": "2020-01-01", "value": "."}]).empty and annual_rates([]).empty


KEY = "fred-key-0123456789abcdef"


def fake_get(calls, fail=None, body=None):
    def get(url, *, timeout=60, headers=None):
        calls.append(url)
        if fail:
            raise urllib.error.HTTPError(url, fail, "x", {}, None)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        assert q["series_id"] == ["DGS10"] and q["api_key"] == [KEY] and q["file_type"] == ["json"]
        return body if body is not None else json.dumps({"observations": OBS}).encode()
    return get


def test_registered_open_bulk_needs_a_personal_key_and_carries_the_fred_notice():
    from causaterra.warehouse import get_source

    s = get_source("us_treasury_10y")
    assert s.tier == "bulk" and s.meta.redistribution == "open" and s.credentials == ("FRED_API_KEY",) and NOTICE in s.meta.attribution


def test_no_key_is_unavailable_and_requests_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    calls: list[str] = []
    monkeypatch.setattr(wh_http, "get_bytes", fake_get(calls))
    status = ingest(DataHome(tmp_path), ["us_treasury_10y"])["us_treasury_10y"]
    assert status.startswith("unavailable") and "FRED_API_KEY" in status and calls == []


def test_full_run_builds_the_annual_table_and_never_stores_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", KEY)
    monkeypatch.setattr(wh_http, "get_bytes", fake_get([]))
    home = DataHome(tmp_path)
    assert ingest(home, ["us_treasury_10y"])["us_treasury_10y"] == "ok"
    t = pd.read_parquet(home.processed / "us_treasury_10y_annual.parquet").set_index("year")
    assert t.loc[2019, "rf_10y"] == pytest.approx(0.03)
    blob = gzip.decompress((home.raw("us_treasury_10y") / "DGS10.json.gz").read_bytes()).decode() + (home.root / "catalog.json").read_text(encoding="utf-8", errors="ignore")
    assert KEY not in blob


@pytest.mark.parametrize("code", [400, 429, 500])
def test_http_error_is_reported_without_the_key_and_saves_nothing(tmp_path, monkeypatch, code):
    monkeypatch.setenv("FRED_API_KEY", KEY)
    monkeypatch.setattr(wh_http, "get_bytes", fake_get([], fail=code))
    home = DataHome(tmp_path)
    status = ingest(home, ["us_treasury_10y"])["us_treasury_10y"]
    assert status.startswith("unavailable") and str(code) in status and KEY not in status and "api_key" not in status
    assert not (home.raw("us_treasury_10y") / "DGS10.json.gz").exists()


def test_unexpected_response_is_reported_not_crashed(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", KEY)
    monkeypatch.setattr(wh_http, "get_bytes", fake_get([], body=b"<html>blocked</html>"))
    assert "unexpected" in ingest(DataHome(tmp_path), ["us_treasury_10y"])["us_treasury_10y"]


def test_offline_build(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", KEY)
    monkeypatch.setattr(wh_http, "get_bytes", fake_get([]))
    home = DataHome(tmp_path)
    ingest(home, ["us_treasury_10y"])
    (home.processed / "us_treasury_10y_annual.parquet").unlink()
    assert ingest(home, ["us_treasury_10y"], fetch=False) == {"us_treasury_10y": "ok"}
