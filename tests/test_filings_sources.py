"""
Step 5b: structured-filings sources (`sec_edgar_facts`). Network access is mocked, so the tests are
offline and deterministic; the companyfacts shape follows the live SEC API.
"""

from __future__ import annotations

import json
import urllib.parse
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


# =========================================================================== UK Companies House
import base64  # noqa: E402

from causaterra.warehouse.filings import (  # noqa: E402
    UKCompaniesHouseAccounts,
    aggregate_versions,
    ch_basic_auth,
    clean_company_number,
    parse_ixbrl_observations,
)

CH_KEY = "test-key-123"
CH_AUTH = "Basic " + base64.b64encode(f"{CH_KEY}:".encode()).decode()


def ixbrl_doc(*, fixed=1000, current=500, revenue="2,000", profit="300", loss=False, prior_fixed=900, assets_direct=None):
    contexts = """
    <xbrli:context id="d2021"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
      <xbrli:period><xbrli:startDate>2021-01-01</xbrli:startDate><xbrli:endDate>2021-12-31</xbrli:endDate></xbrli:period></xbrli:context>
    <xbrli:context id="d2020"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
      <xbrli:period><xbrli:startDate>2020-01-01</xbrli:startDate><xbrli:endDate>2020-12-31</xbrli:endDate></xbrli:period></xbrli:context>
    <xbrli:context id="i2021"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
      <xbrli:period><xbrli:instant>2021-12-31</xbrli:instant></xbrli:period></xbrli:context>
    <xbrli:context id="i2020"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
      <xbrli:period><xbrli:instant>2020-12-31</xbrli:instant></xbrli:period></xbrli:context>
    <xbrli:context id="seg"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>
      <xbrli:segment><xbrldi:explicitMember dimension="core:Dim">core:Member</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
      <xbrli:period><xbrli:startDate>2021-01-01</xbrli:startDate><xbrli:endDate>2021-12-31</xbrli:endDate></xbrli:period></xbrli:context>
    <xbrli:context id="q4"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
      <xbrli:period><xbrli:startDate>2021-10-01</xbrli:startDate><xbrli:endDate>2021-12-31</xbrli:endDate></xbrli:period></xbrli:context>
    <xbrli:unit id="GBP"><xbrli:measure>iso4217:GBP</xbrli:measure></xbrli:unit>
    <xbrli:unit id="pure"><xbrli:measure>xbrli:pure</xbrli:measure></xbrli:unit>"""
    nf = lambda n, c, v, extra="": f'<ix:nonFraction name="{n}" contextRef="{c}" unitRef="GBP" scale="3" {extra}>{v}</ix:nonFraction>'  # noqa: E731
    sign = 'sign="-"' if loss else ""
    body = [
        nf("core:FixedAssets", "i2021", f"{fixed:,}"),
        nf("core:CurrentAssets", "i2021", f"{current:,}"),
        nf("core:FixedAssets", "i2020", f"{prior_fixed:,}"),
        nf("core:CurrentAssets", "i2020", "300"),
        nf("core:Turnover", "d2021", revenue),
        nf("core:ProfitLoss", "d2021", profit, sign),
        nf("core:ProfitLoss", "d2020", "0", 'format="ixt:zerodash"'),
        nf("core:ProfitLoss", "seg", "777"),  # dimensional: ignored
        nf("core:Turnover", "q4", "555"),  # a quarter: ignored
        '<ix:nonFraction name="core:Ratio" contextRef="d2021" unitRef="pure" scale="0">12</ix:nonFraction>',
    ]
    if assets_direct is not None:
        body.append(nf("ifrs-full:Assets", "i2021", f"{assets_direct:,}"))
    return (
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
        'xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:core="c"><body>'
        f"<ix:header><ix:resources>{contexts}</ix:resources></ix:header><p>" + "".join(body) + "</p></body></html>"
    ).encode()


def test_company_number_and_auth_helpers():
    assert clean_company_number("1833679") == "01833679" and clean_company_number(" sc123456 ") == "SC123456"
    assert clean_company_number("NI12345") == "NI012345" and clean_company_number("n/a") is None
    assert clean_company_number(None) is None
    assert ch_basic_auth("k") == "Basic " + base64.b64encode(b"k:").decode()


def test_parse_ixbrl_scales_derives_assets_and_skips_dimensional_and_short_periods():
    rows = parse_ixbrl_observations(ixbrl_doc())
    by = {(r["concept"], r["period_end"]): r for r in rows}
    a21, a20 = by[("total_assets", "2021-12-31")], by[("total_assets", "2020-12-31")]
    assert a21["value"] == 1_500_000.0 and a21["derived"] and a21["unit"] == "GBP" and a21["tag"] == "FixedAssets+CurrentAssets"
    assert a20["value"] == 1_200_000.0  # comparative period is kept: it is the later-restatement signal
    assert by[("total_revenue", "2021-12-31")]["value"] == 2_000_000.0  # not the 555 quarter
    assert by[("net_income", "2021-12-31")]["value"] == 300_000.0  # not the 777 dimensional fact
    assert by[("net_income", "2020-12-31")]["value"] == 0.0  # ixt:zerodash
    assert not [r for r in rows if r["unit"] == "PURE"]


def test_parse_ixbrl_negative_sign_and_direct_assets_win_over_derivation():
    rows = parse_ixbrl_observations(ixbrl_doc(loss=True, assets_direct=9_000))
    by = {(r["concept"], r["period_end"]): r for r in rows}
    assert by[("net_income", "2021-12-31")]["value"] == -300_000.0
    a = by[("total_assets", "2021-12-31")]
    assert a["value"] == 9_000_000.0 and not a["derived"] and a["taxonomy"] == "ifrs-full"
    assert parse_ixbrl_observations(b"<html><body>no facts</body></html>") == []


def test_aggregate_versions_first_latest_and_restatement():
    def o(doc, filed, value, end="2021-12-31"):
        return {"firm_id": "F", "concept": "total_assets", "period_end": end, "unit": "GBP", "taxonomy": "derived",
                "tag": "t", "derived": True, "value": value, "filed": filed, "form": "AA", "doc_id": doc}

    out = aggregate_versions(pd.DataFrame([o("b", "2023-03-01", 110.0), o("a", "2022-03-01", 100.0),
                                           o("c", "2023-03-01", 110.0, end="2022-12-31")]))
    r = out[out.period_end == "2021-12-31"].iloc[0]
    assert (r["value_first"], r["filed_first"], r["value_latest"], r["filed_latest"], r["n_values"]) == (
        100.0, "2022-03-01", 110.0, "2023-03-01", 2)
    assert out[out.period_end == "2022-12-31"].iloc[0]["n_values"] == 1


# ---- source ---------------------------------------------------------------------------------
DOC_URL = "https://document-api.company-information.service.gov.uk/document/{}"
HISTORY = [
    {"transaction_id": "T22", "date": "2022-03-01", "type": "AA", "category": "accounts",
     "description_values": {"made_up_date": "2021-12-31"}, "links": {"document_metadata": DOC_URL.format("D22")}},
    {"transaction_id": "T23", "date": "2023-03-01", "type": "AA", "category": "accounts",
     "description_values": {"made_up_date": "2022-12-31"}, "links": {"document_metadata": DOC_URL.format("D23")}},
    {"transaction_id": "T08", "date": "2008-03-01", "type": "AA", "category": "accounts",
     "description_values": {"made_up_date": "2007-12-31"}, "links": {"document_metadata": DOC_URL.format("D08")}},
]


def fake_ch(calls, *, status=None):
    docs = {"D22": ixbrl_doc(prior_fixed=900), "D23": ixbrl_doc(fixed=1100, prior_fixed=950)}  # D23 restates 2021 comparative

    def get_json(url, *, timeout=30, headers=None):
        calls.append(url)
        assert (headers or {}).get("Authorization") == CH_AUTH
        if status:
            raise urllib.error.HTTPError(url, status, "x", {}, None)
        if "/search/companies" in url:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["q"][0]
            if q == "Twin Ltd":
                return {"items": [{"title": "TWIN LIMITED", "company_number": "111", "company_status": "active"},
                                  {"title": "Twin Ltd", "company_number": "222", "company_status": "active"}]}
            return {"items": [{"title": "Vodafone Group Public Limited Company", "company_number": "01833679", "company_status": "active"},
                              {"title": "Vodafone Group Services Ltd", "company_number": "03802001", "company_status": "active"}]}
        if "/company/01833679/filing-history" in url:
            start = int(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["start_index"][0])
            return {"items": HISTORY[start:start + 2], "total_count": 3, "start_index": start}
        if "/company/" in url:
            return None  # 404 handled by caller below
        did = url.rsplit("/", 1)[-1]
        if did in docs:
            return {"resources": {"application/xhtml+xml": {}, "application/pdf": {}}}
        return {"resources": {"application/pdf": {}}}  # old scanned filing: no iXBRL

    def get_bytes(url, *, timeout=60, headers=None):
        calls.append(url)
        assert (headers or {}).get("Authorization") == CH_AUTH and headers["Accept"] == "application/xhtml+xml"
        return docs[url.split("/document/")[1].split("/")[0]]

    return get_json, get_bytes


CH_UNIVERSE = pd.DataFrame(
    {
        "firm_id": ["F_CN", "F_GLEIF", "F_NAME", "F_TWIN", "F_NOPE"],
        "company_number": ["1833679", None, None, None, None],
        "name": [None, None, "Vodafone Group Public Limited Company", "Twin Ltd", None],
    }
)


@pytest.fixture
def ch_env(monkeypatch):
    monkeypatch.setattr(UKCompaniesHouseAccounts, "min_interval", 0.0)
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", CH_KEY)


def test_ch_registered_scoped_needs_key(tmp_path, monkeypatch):
    s = get_source("uk_ch_accounts")
    assert s.tier == "scoped" and s.credentials == ("COMPANIES_HOUSE_API_KEY",) and s.licence == "OGL-3.0"
    monkeypatch.delenv("COMPANIES_HOUSE_API_KEY", raising=False)
    calls: list[str] = []
    gj, gb = fake_ch(calls)
    monkeypatch.setattr(wh_http, "get_json", gj)
    status = ingest(DataHome(tmp_path), ["uk_ch_accounts"], universe=CH_UNIVERSE)["uk_ch_accounts"]
    assert status.startswith("unavailable") and "COMPANIES_HOUSE_API_KEY" in status and calls == []


def test_ch_fetch_build_end_to_end(tmp_path, ch_env, monkeypatch):
    calls: list[str] = []
    gj, gb = fake_ch(calls)
    monkeypatch.setattr(wh_http, "get_json", gj)
    monkeypatch.setattr(wh_http, "get_bytes", gb)
    home = DataHome(tmp_path)
    # A firm resolved earlier by the GLEIF source: its Companies House number is reused, no search needed.
    write = pd.DataFrame({"firm_id": ["F_GLEIF"], "registry_authority_id": ["RA000585"], "registry_entity_id": ["1833679"]})
    write.to_parquet(home.processed / "gleif_lei.parquet")
    assert ingest(home, ["uk_ch_accounts"], universe=CH_UNIVERSE) == {"uk_ch_accounts": "ok"}

    cw = pd.read_parquet(home.processed / "uk_ch_crosswalk.parquet").set_index("firm_id")
    assert cw.loc["F_CN", "match"] == "company_number" and cw.loc["F_CN", "company_number"] == "01833679"
    assert cw.loc["F_GLEIF", "match"] == "gleif_registry"
    assert cw.loc["F_NAME", "match"] == "name_exact" and cw.loc["F_NAME", "company_number"] == "01833679"
    assert cw.loc["F_TWIN", "match"] == "ambiguous" and pd.isna(cw.loc["F_TWIN", "company_number"])
    assert cw.loc["F_NOPE", "match"] == "unmatched"
    # Coverage is explicit: 2 accounts filings since year_min, both with iXBRL; the 2007 one is out of range.
    assert cw.loc["F_CN", "accounts_filings"] == 2 and cw.loc["F_CN", "ixbrl_documents"] == 2
    assert pd.isna(cw.loc["F_NOPE", "accounts_filings"])

    f = pd.read_parquet(home.processed / "uk_ch_accounts_facts.parquet")
    assert set(f["firm_id"]) == {"F_CN", "F_GLEIF", "F_NAME"}  # one company, three firms pointing at it
    a21 = f[(f.firm_id == "F_CN") & (f.concept == "total_assets") & (f.period_end == "2021-12-31")].iloc[0]
    # FY2021 as filed in 2022 (1,000+500)k, restated as a comparative in the 2023 filing ... fixed assets unchanged (i2021 in D23 = 1,100)
    assert a21["value_first"] == 1_500_000.0 and a21["filed_first"] == "2022-03-01"
    assert a21["value_latest"] == 1_600_000.0 and a21["filed_latest"] == "2023-03-01" and a21["n_values"] == 2

    assert ("uk_ch_accounts" in home.catalog()) and any(
        k.endswith(".xhtml") for k in home.catalog()["uk_ch_accounts"]["fetch"]["files"])
    firms = home.read_entity("firms").set_index("firm_id")
    assert firms.loc["F_CN", "company_number"] == "01833679"
    # 2007 accounts are before year_min: neither metadata nor document is requested
    assert not [c for c in calls if "D08" in c]


def test_ch_pagination_resume_and_refresh_and_offline_build(tmp_path, ch_env, monkeypatch):
    calls: list[str] = []
    gj, gb = fake_ch(calls)
    monkeypatch.setattr(wh_http, "get_json", gj)
    monkeypatch.setattr(wh_http, "get_bytes", gb)
    home = DataHome(tmp_path)
    uni = CH_UNIVERSE.iloc[:1]
    ingest(home, ["uk_ch_accounts"], universe=uni)
    pages = [c for c in calls if "filing-history" in c]
    assert len(pages) == 2  # total_count 3 served two at a time
    n = len(calls)
    ingest(home, ["uk_ch_accounts"], universe=uni)
    assert len(calls) == n  # everything cached
    ingest(home, ["uk_ch_accounts"], universe=uni, refresh=True)
    assert len(calls) == 2 * n
    (home.processed / "uk_ch_accounts_facts.parquet").unlink()
    assert ingest(home, ["uk_ch_accounts"], fetch=False) == {"uk_ch_accounts": "ok"}
    assert len(calls) == 2 * n and (home.processed / "uk_ch_accounts_facts.parquet").exists()


@pytest.mark.parametrize("code,hint", [(401, "COMPANIES_HOUSE_API_KEY"), (429, "600 requests")])
def test_ch_http_errors_are_reported(tmp_path, ch_env, monkeypatch, code, hint):
    gj, gb = fake_ch([], status=code)
    monkeypatch.setattr(wh_http, "get_json", gj)
    status = ingest(DataHome(tmp_path), ["uk_ch_accounts"], universe=CH_UNIVERSE)["uk_ch_accounts"]
    assert status.startswith("unavailable") and str(code) in status and hint in status


def test_ch_pdf_only_filer_is_visible_in_the_crosswalk(tmp_path, ch_env, monkeypatch):
    calls: list[str] = []
    gj, gb = fake_ch(calls)

    def pdf_only(url, *, timeout=30, headers=None):
        out = gj(url, timeout=timeout, headers=headers)
        if isinstance(out, dict) and "application/xhtml+xml" in (out.get("resources") or {}):
            return {"resources": {"application/pdf": {}}}
        return out

    monkeypatch.setattr(wh_http, "get_json", pdf_only)
    monkeypatch.setattr(wh_http, "get_bytes", gb)
    home = DataHome(tmp_path)
    assert ingest(home, ["uk_ch_accounts"], universe=CH_UNIVERSE.iloc[:1]) == {"uk_ch_accounts": "ok"}
    cw = pd.read_parquet(home.processed / "uk_ch_crosswalk.parquet").iloc[0]
    assert cw["accounts_filings"] == 2 and cw["ixbrl_documents"] == 0
    assert len(pd.read_parquet(home.processed / "uk_ch_accounts_facts.parquet")) == 0
