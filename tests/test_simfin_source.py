"""
Step 5b: `simfin_statements`. Network mocked; response shapes follow the live SimFin v3 API
(checked 2026-12-15: companies/list entries and companies/statements/compact payloads).
"""

from __future__ import annotations

import json
import urllib.error

import pandas as pd
import pytest

from causaterra.warehouse import DataHome, get_source, ingest
from causaterra.warehouse import http as wh_http
from causaterra.warehouse.simfin import SimFinStatements, extract_statement_facts, match_simfin

KEY = "sf-secret-key-123"

COMPANIES = [
    {"id": 111052, "name": "APPLE INC", "ticker": "AAPL", "isin": "US0378331005"},
    {"id": 222, "name": "BP PLC", "ticker": "BP.L", "isin": "GB0007980591"},
    {"id": 333, "name": "BP P L C ADR", "ticker": "BP", "isin": "US0556221044"},
    {"id": 401, "name": "TWIN ONE", "ticker": "TWN", "isin": "XX0000000001"},
    {"id": 402, "name": "TWIN TWO", "ticker": "TWN", "isin": "XX0000000002"},
]

PL_COLS = ["Fiscal Period", "Fiscal Year", "Report Date", "Publish Date", "Restated", "Source", "TTM", "Revenue",
           "Sales & Services Revenue", "Net Income", "Research & Development"]
BS_COLS = ["Fiscal Period", "Fiscal Year", "Report Date", "Publish Date", "Restated", "Source", "TTM", "Total Assets",
           "Short Term Debt", "Long Term Debt"]
CF_COLS = ["Fiscal Period", "Fiscal Year", "Report Date", "Publish Date", "Restated", "Source", "TTM",
           "Change in Fixed Assets & Intangibles", "Acquisition of Fixed Assets & Intangibles"]


def payload(sid=111052, currency="USD"):
    return [
        {
            "id": sid, "name": "X", "ticker": "T", "currency": currency, "template": "GENERAL",
            "statements": [
                {"statement": "PL", "columns": PL_COLS, "data": [
                    ["FY", 2022, "2022-09-30", "2022-10-28", 1, "https://sec/1", 0, None, 394.0, 99.0, -26.0],
                    ["FY", 2023, "2023-09-30", "2023-11-03", 0, "https://sec/2", 0, 383.0, 380.0, 97.0, None],
                    ["Q4", 2023, "2023-09-30", "2023-11-03", 0, "https://sec/2", 1, 999.0, None, 999.0, None],  # TTM
                ]},
                {"statement": "BS", "columns": BS_COLS, "data": [
                    ["Q4", 2022, "2022-09-30", "2022-10-28", 1, "https://sec/1", 0, 352.0, 10.0, 98.0],
                ]},
                {"statement": "CF", "columns": CF_COLS, "data": [
                    ["FY", 2022, "2022-09-30", "2022-10-28", 1, "https://sec/1", 0, None, -11.0],
                ]},
            ],
        }
    ]


# ----------------------------------------------------------------------------- pure functions
def test_match_order_exact_only_and_ambiguity():
    uni = pd.DataFrame({
        "firm_id": ["A", "B", "C", "D", "E", "F"],
        "simfin_id": ["111052", None, None, None, None, None],
        "isin": [None, "gb0007980591", None, None, None, None],
        "ticker": [None, "WRONG", "BP", "TWN", "AAPL.O", "NOPE"],
    })
    cw = match_simfin(uni, COMPANIES).set_index("firm_id")
    assert cw.loc["A", "match"] == "simfin_id" and cw.loc["A", "simfin_id"] == 111052
    assert cw.loc["B", "match"] == "isin" and cw.loc["B", "simfin_id"] == 222  # ISIN beats a wrong ticker
    assert cw.loc["C", "match"] == "ticker" and cw.loc["C", "simfin_id"] == 333  # "BP" is not "BP.L"
    assert cw.loc["D", "match"] == "ambiguous" and pd.isna(cw.loc["D", "simfin_id"])
    assert cw.loc["E", "match"] == "unmatched"  # no exchange-suffix stripping
    assert cw.loc["F", "match"] == "unmatched"


def test_extract_skips_ttm_falls_back_to_next_column_and_keeps_provider_signs():
    rows = extract_statement_facts(payload())
    by = {(r["concept"], r["period_end"]): r for r in rows}
    assert by[("total_revenue", "2022-09-30")]["value"] == 394.0  # "Revenue" empty -> "Sales & Services Revenue"
    assert by[("total_revenue", "2022-09-30")]["source_column"] == "Sales & Services Revenue"
    assert by[("total_revenue", "2023-09-30")]["source_column"] == "Revenue"
    assert by[("total_revenue", "2023-09-30")]["value"] == 383.0  # the TTM row (999) is ignored
    assert by[("rnd_expense", "2022-09-30")]["value"] == -26.0  # sign kept as delivered
    assert ("rnd_expense", "2023-09-30") not in by  # null stays absent, not zero
    bs = by[("total_assets", "2022-09-30")]
    assert (bs["currency"], bs["publish_date"], bs["restated"], bs["source_url"]) == ("USD", "2022-10-28", True, "https://sec/1")
    assert by[("short_term_debt", "2022-09-30")]["value"] == 10.0 and by[("long_term_debt", "2022-09-30")]["value"] == 98.0
    assert by[("capex", "2022-09-30")]["source_column"] == "Acquisition of Fixed Assets & Intangibles"
    assert by[("total_revenue", "2023-09-30")]["restated"] is False


def test_extract_handles_junk():
    assert extract_statement_facts({"error": "x"}) == [] and extract_statement_facts([]) == []
    assert extract_statement_facts([{"statements": [{"statement": "BS", "columns": [], "data": []}]}]) == []


# ----------------------------------------------------------------------------- source
UNIVERSE = pd.DataFrame({"firm_id": ["F_AAPL", "F_BP", "F_TWIN", "F_NOPE"],
                         "isin": ["US0378331005", None, None, None], "ticker": [None, "BP.L", "TWN", None]})


def fake(calls, hdrs=None, status=None):
    def get_bytes(url, *, timeout=60, headers=None):
        calls.append(url)
        if hdrs is not None:
            hdrs.append(dict(headers or {}))
        if status:
            raise urllib.error.HTTPError(url, status, "x", {}, None)
        if url.endswith("/companies/list"):
            return json.dumps(COMPANIES).encode()
        if "statements/compact" in url:
            sid = int(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["id"][0])
            if sid == 222:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            return json.dumps(payload(sid, "GBP" if sid == 222 else "USD")).encode()
        raise AssertionError(url)

    return get_bytes


import urllib.parse  # noqa: E402


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(SimFinStatements, "min_interval", 0.0)
    monkeypatch.setenv("SIMFIN_API_KEY", KEY)
    monkeypatch.setattr("time.sleep", lambda s: None)


def test_registered_scoped_fetch_only_with_credential():
    s = get_source("simfin_statements")
    assert s.tier == "scoped" and s.meta.redistribution == "fetch_only" and s.credentials == ("SIMFIN_API_KEY",)


def test_missing_key_is_unavailable_and_requests_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("SIMFIN_API_KEY", raising=False)
    calls: list[str] = []
    monkeypatch.setattr(wh_http, "get_bytes", fake(calls))
    status = ingest(DataHome(tmp_path), ["simfin_statements"], universe=UNIVERSE)["simfin_statements"]
    assert status.startswith("unavailable") and "SIMFIN_API_KEY" in status and calls == []


def test_fetch_build_keeps_key_private_and_spine_untouched(tmp_path, monkeypatch):
    calls, hdrs = [], []
    monkeypatch.setattr(wh_http, "get_bytes", fake(calls, hdrs))
    home = DataHome(tmp_path)
    assert ingest(home, ["simfin_statements"], universe=UNIVERSE) == {"simfin_statements": "ok"}
    assert all(h.get("Authorization") == f"api-key {KEY}" for h in hdrs)

    cw = pd.read_parquet(home.processed / "simfin_crosswalk.parquet").set_index("firm_id")
    assert cw.loc["F_AAPL", "match"] == "isin" and cw.loc["F_AAPL", "facts_status"] == "ok"
    assert cw.loc["F_BP", "match"] == "ticker" and cw.loc["F_BP", "facts_status"] == "not_fetched"  # SimFin 404
    assert cw.loc["F_TWIN", "match"] == "ambiguous" and cw.loc["F_NOPE", "match"] == "unmatched"

    f = pd.read_parquet(home.processed / "simfin_facts.parquet")
    assert set(f["firm_id"]) == {"F_AAPL"} and set(f["currency"]) == {"USD"}
    assert set(f["concept"]) >= {"total_assets", "total_revenue", "net_income", "capex"}

    # Commercial data must not leak into the open spine.
    assert not home.entity_path("firms").exists()
    # The key appears nowhere on disk the framework writes.
    blob = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in home.root.rglob("*") if p.is_file() and p.suffix in {".json", ".csv"})
    assert KEY not in blob
    assert json.loads((home.raw("simfin_statements") / "index.json").read_text())["222"] == "no_statements"


def test_resume_refresh_and_offline_build(tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(wh_http, "get_bytes", fake(calls))
    home = DataHome(tmp_path)
    ingest(home, ["simfin_statements"], universe=UNIVERSE)
    n = len(calls)
    assert n == 3  # list + AAPL statements + BP statements (404)
    ingest(home, ["simfin_statements"], universe=UNIVERSE)
    assert len(calls) == n  # raw files, the cached list and the remembered 404 cost no calls
    ingest(home, ["simfin_statements"], universe=UNIVERSE, refresh=True)
    assert len(calls) == 2 * n
    (home.processed / "simfin_facts.parquet").unlink()
    before = len(calls)
    assert ingest(home, ["simfin_statements"], fetch=False) == {"simfin_statements": "ok"}
    assert len(calls) == before and (home.processed / "simfin_facts.parquet").exists()


def test_429_is_retried_then_succeeds(tmp_path, monkeypatch):
    good, seen = fake([]), {"n": 0}

    def limited(url, *, timeout=60, headers=None):
        if "statements/compact" in url:
            seen["n"] += 1
            if seen["n"] <= 2:
                raise urllib.error.HTTPError(url, 429, "slow", {}, None)
        return good(url, timeout=timeout, headers=headers)

    monkeypatch.setattr(wh_http, "get_bytes", limited)
    assert ingest(DataHome(tmp_path), ["simfin_statements"], universe=UNIVERSE.iloc[:1]) == {"simfin_statements": "ok"}
    assert seen["n"] == 3


@pytest.mark.parametrize("code,hint", [(429, "rate limited"), (401, "check SIMFIN_API_KEY")])
def test_http_errors_reported_without_the_key(tmp_path, monkeypatch, code, hint):
    good = fake([])

    def failing(url, *, timeout=60, headers=None):
        if url.endswith("/companies/list"):
            return good(url, timeout=timeout, headers=headers)
        raise urllib.error.HTTPError(url, code, "x", {}, None)

    monkeypatch.setattr(wh_http, "get_bytes", failing)
    status = ingest(DataHome(tmp_path), ["simfin_statements"], universe=UNIVERSE.iloc[:1])["simfin_statements"]
    assert status.startswith("unavailable") and str(code) in status and hint in status and KEY not in status
