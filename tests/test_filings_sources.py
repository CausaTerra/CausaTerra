"""
Step 5b: structured-filings sources (`sec_edgar_facts`). Network access is mocked, so the tests are
offline and deterministic; the companyfacts shape follows the live SEC API.
"""

from __future__ import annotations

import json
import urllib.error

import pandas as pd
import pytest

from causaterra.warehouse import DataHome, get_source, ingest
from causaterra.warehouse import http as wh_http
from causaterra.warehouse.filings import (
    SECEdgarFacts,
    clean_cik,
    extract_annual_facts,
    match_ciks,
)

UA = "Test Org tester@example.org"


def fact(end, val, form="10-K", filed="2022-02-01", start=None, accn="0001"):
    e = {"end": end, "val": val, "form": form, "filed": filed, "accn": accn}
    if start:
        e["start"] = start
    return e


US_FACTS = {
    "us-gaap": {
        "Assets": {
            "units": {
                "USD": [
                    fact("2020-12-31", 100, filed="2021-02-01", accn="a1"),
                    fact("2020-12-31", 105, form="10-K/A", filed="2021-06-01", accn="a2"),  # restated
                    fact("2021-12-31", 120, filed="2022-02-01", accn="a3"),
                    fact("2021-03-31", 999, form="10-Q", filed="2021-05-01"),  # not an annual form
                    fact("2008-12-31", 1, filed="2009-02-01"),  # before XBRL data starts
                ]
            }
        },
        "Revenues": {
            "units": {
                "USD": [
                    fact("2021-12-31", 50, start="2021-01-01"),
                    fact("2021-12-31", 15, start="2021-10-01"),  # a quarter inside a 10-K: ignored
                    fact("2020-12-31", 41, start="2020-01-01", filed="2021-02-01"),
                ]
            }
        },
        "RevenueFromContractWithCustomerExcludingAssessedTax": {
            "units": {"USD": [fact("2021-12-31", 52, start="2021-01-01")]}  # higher priority than Revenues
        },
        "SalesRevenueNet": {"units": {"USD": [fact("2019-12-31", 40, start="2019-01-01", filed="2020-02-01")]}},
        "NetIncomeLoss": {
            "units": {
                "USD": [fact("2021-12-31", 9, start="2021-01-01")],
                "USD/shares": [fact("2021-12-31", 0.5, start="2021-01-01")],  # per-share: not a currency amount
            }
        },
        "WeightedAverageNumberOfSharesOutstandingBasic": {"units": {"shares": [fact("2021-12-31", 7)]}},
    }
}
IFRS_FACTS = {"ifrs-full": {"Assets": {"units": {"EUR": [fact("2021-12-31", 70, form="20-F")]}}}}

SEC_TICKERS = {
    "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    "1": {"cik_str": 789019, "ticker": "MSFT", "title": "MICROSOFT CORP"},
    "2": {"cik_str": 1111111, "ticker": "ACM1", "title": "Acme Corp"},
    "3": {"cik_str": 2222222, "ticker": "ACM2", "title": "Acme Corporation"},
    "4": {"cik_str": 3333333, "ticker": "EUR", "title": "Euro Firm SE"},
}


# --------------------------------------------------------------------------- pure functions
def test_clean_cik():
    assert clean_cik("0000320193") == 320193 and clean_cik(320193.0 if False else 320193) == 320193
    assert clean_cik("CIK 0000789019") == 789019 and clean_cik(None) is None and clean_cik("n/a") is None


def test_extract_annual_facts_selects_annual_priority_tag_and_keeps_restatements():
    rows = extract_annual_facts(US_FACTS)
    by = {(r["concept"], r["period_end"]): r for r in rows}

    a20 = by[("total_assets", "2020-12-31")]
    assert (a20["value_first"], a20["value_latest"], a20["n_values"]) == (100.0, 105.0, 2)
    assert (a20["filed_first"], a20["filed_latest"], a20["form_latest"]) == ("2021-02-01", "2021-06-01", "10-K/A")
    assert by[("total_assets", "2021-12-31")]["n_values"] == 1
    assert ("total_assets", "2021-03-31") not in by and ("total_assets", "2008-12-31") not in by

    # Highest-priority revenue tag wins per period; quarterly facts are ignored; older periods fall back.
    r21 = by[("total_revenue", "2021-12-31")]
    assert r21["value_latest"] == 52.0 and r21["tag"] == "RevenueFromContractWithCustomerExcludingAssessedTax"
    assert by[("total_revenue", "2020-12-31")]["tag"] == "Revenues"
    assert by[("total_revenue", "2019-12-31")]["tag"] == "SalesRevenueNet"  # firm changed tags; no years lost

    ni = [r for r in rows if r["concept"] == "net_income"]
    assert len(ni) == 1 and ni[0]["unit"] == "USD"  # per-share and share-count units are excluded
    assert not [r for r in rows if r["unit"] in ("shares", "USD/shares")]


def test_extract_annual_facts_handles_ifrs_and_empty():
    (r,) = extract_annual_facts(IFRS_FACTS)
    assert (r["taxonomy"], r["unit"], r["value_latest"], r["form_first"]) == ("ifrs-full", "EUR", 70.0, "20-F")
    assert extract_annual_facts({}) == []


def test_match_ciks_order_and_no_fuzzy_matches():
    uni = pd.DataFrame(
        {
            "firm_id": ["F1", "F2", "F3", "F4", "F5", "F6"],
            "cik": ["0000320193", None, None, None, None, None],
            "ticker": [None, "msft", None, None, None, None],
            "name": [None, None, "Microsoft Corporation", "Acme Inc", "Nobody Ltd", "Apple Computer"],
        }
    )
    cw = match_ciks(uni, SEC_TICKERS).set_index("firm_id")
    assert cw.loc["F1", "match"] == "cik" and cw.loc["F1", "sec_title"] == "Apple Inc."
    assert cw.loc["F2", "match"] == "ticker" and cw.loc["F2", "cik"] == 789019
    assert cw.loc["F3", "match"] == "name_exact" and cw.loc["F3", "cik"] == 789019
    assert cw.loc["F4", "match"] == "ambiguous" and pd.isna(cw.loc["F4", "cik"])  # two SEC registrants called Acme
    assert cw.loc["F5", "match"] == "unmatched"
    assert cw.loc["F6", "match"] == "unmatched"  # "Apple Computer" is not "Apple Inc."; no prefix guessing
    # (legal forms such as Inc./Corp. are ignored, so "Apple" alone would match "Apple Inc.")


# --------------------------------------------------------------------------- source
UNIVERSE = pd.DataFrame(
    {
        "firm_id": ["F_AAPL", "F_EUR", "F_GONE", "F_NOPE"],
        "cik": ["0000320193", None, "0009999999", None],
        "ticker": [None, "EUR", None, None],
        "name": [None, None, None, "Nobody Ltd"],
    }
)


def fake_sec(calls, seen_ua=None, fail_code=None):
    def get_bytes(url, *, timeout=60, headers=None):
        calls.append(url)
        if seen_ua is not None:
            seen_ua.append((headers or {}).get("User-Agent"))
        if fail_code:
            raise urllib.error.HTTPError(url, fail_code, "denied", {}, None)
        if url.endswith("company_tickers.json"):
            return json.dumps(SEC_TICKERS).encode()
        if "CIK0000320193" in url:
            return json.dumps({"cik": 320193, "facts": US_FACTS}).encode()
        if "CIK0003333333" in url:
            return json.dumps({"cik": 3333333, "facts": IFRS_FACTS}).encode()
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    return get_bytes


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(SECEdgarFacts, "min_interval", 0.0)
    monkeypatch.setenv("SEC_USER_AGENT", UA)


def test_registered_scoped_open_and_needs_credential():
    s = get_source("sec_edgar_facts")
    assert s.tier == "scoped" and s.meta.redistribution == "open" and s.credentials == ("SEC_USER_AGENT",)


def test_missing_user_agent_is_unavailable_and_nothing_is_requested(tmp_path, monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    calls: list[str] = []
    monkeypatch.setattr(wh_http, "get_bytes", fake_sec(calls))
    status = ingest(DataHome(tmp_path), ["sec_edgar_facts"], universe=UNIVERSE)["sec_edgar_facts"]
    assert status.startswith("unavailable") and "SEC_USER_AGENT" in status and calls == []


def test_fetch_build_writes_facts_crosswalk_and_spine(tmp_path, monkeypatch):
    calls, uas = [], []
    monkeypatch.setattr(wh_http, "get_bytes", fake_sec(calls, uas))
    home = DataHome(tmp_path)
    assert ingest(home, ["sec_edgar_facts"], universe=UNIVERSE) == {"sec_edgar_facts": "ok"}
    assert set(uas) == {UA}  # the caller's own identification is what is sent

    cw = pd.read_parquet(home.processed / "sec_edgar_crosswalk.parquet").set_index("firm_id")
    assert cw.loc["F_AAPL", "cik"] == "0000320193" and cw.loc["F_EUR", "match"] == "ticker"
    assert cw.loc["F_GONE", "facts_status"] == "no_facts" and cw.loc["F_NOPE", "facts_status"] == "unmatched"

    facts = pd.read_parquet(home.processed / "sec_edgar_facts.parquet")
    assert set(facts["firm_id"]) == {"F_AAPL", "F_EUR"}
    a20 = facts[(facts.firm_id == "F_AAPL") & (facts.concept == "total_assets") & (facts.year == 2020)].iloc[0]
    assert (a20["value_first"], a20["value_latest"], a20["n_values"]) == (100.0, 105.0, 2)
    eur = facts[facts.firm_id == "F_EUR"].iloc[0]
    assert eur["unit"] == "EUR" and eur["taxonomy"] == "ifrs-full"

    firms = home.read_entity("firms").set_index("firm_id")
    assert firms.loc["F_AAPL", "cik"] == "0000320193"  # 10 digits, leading zeros kept
    assert "F_NOPE" not in firms.index

    files = home.catalog()["sec_edgar_facts"]["build"]["files"]
    assert any(k.endswith("entities/firms.parquet") for k in files)
    raw = home.catalog()["sec_edgar_facts"]["fetch"]["files"]
    assert any(k.endswith("CIK0000320193.json") for k in raw)  # provider bytes are hashed as received


def test_resume_refresh_and_universe_free_offline_build(tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(wh_http, "get_bytes", fake_sec(calls))
    home = DataHome(tmp_path)
    ingest(home, ["sec_edgar_facts"], universe=UNIVERSE)
    first = len(calls)
    assert first == 4  # tickers + AAPL + EUR + the 404 company
    ingest(home, ["sec_edgar_facts"], universe=UNIVERSE)
    assert len(calls) == first  # raw files and the 404 are remembered
    ingest(home, ["sec_edgar_facts"], universe=UNIVERSE, refresh=True)
    assert len(calls) == 2 * first

    fresh = DataHome(tmp_path)
    (fresh.processed / "sec_edgar_facts.parquet").unlink()
    assert ingest(fresh, ["sec_edgar_facts"], fetch=False) == {"sec_edgar_facts": "ok"}  # no universe, no network
    assert len(calls) == 2 * first and (fresh.processed / "sec_edgar_facts.parquet").exists()


@pytest.mark.parametrize("code", [403, 429])
def test_sec_refusal_points_at_the_contact_string_and_saves_progress(tmp_path, monkeypatch, code):
    monkeypatch.setattr(wh_http, "get_bytes", fake_sec([], fail_code=code))
    status = ingest(DataHome(tmp_path), ["sec_edgar_facts"], universe=UNIVERSE)["sec_edgar_facts"]
    assert status.startswith("unavailable") and str(code) in status and "real contact" in status


def test_mid_run_failure_resumes(tmp_path, monkeypatch):
    calls: list[str] = []
    good = fake_sec(calls)
    state = {"fail": True}

    def flaky(url, *, timeout=60, headers=None):
        if state["fail"] and "CIK0003333333" in url:
            raise urllib.error.URLError("boom")
        return good(url, timeout=timeout, headers=headers)

    monkeypatch.setattr(wh_http, "get_bytes", flaky)
    home = DataHome(tmp_path)
    assert ingest(home, ["sec_edgar_facts"], universe=UNIVERSE)["sec_edgar_facts"].startswith("unavailable")
    assert (home.raw("sec_edgar_facts") / "CIK0000320193.json").exists()
    state["fail"] = False
    assert ingest(home, ["sec_edgar_facts"], universe=UNIVERSE) == {"sec_edgar_facts": "ok"}
