"""
Step 5b: entity-spine sources (`gleif_lei`, `openfigi`). All network access is mocked, so the
tests are offline and deterministic; response shapes were checked against the live APIs.
"""

from __future__ import annotations

import urllib.error

import numpy as np
import pandas as pd
import pytest

from causaterra.core.keys import EntityCrosswalk
from causaterra.warehouse import DataHome, SourceUnavailable, get_source, ingest, list_sources
from causaterra.warehouse import http as wh_http
from causaterra.warehouse.spine import (
    GLEIFLEI,
    OpenFIGI,
    clean_lei,
    normalize_name,
    parse_gleif_record,
    pick_exact_name_match,
    pick_figi,
)

APPLE = "HWUPKR0MPOU8FGXBT394"
APPLE_FORD = "254900KZR24L5GN8TE52"
SUB = "5493001KJTIIGC8Y1R12"
PARENT = "529900T8BM49AURSDO55"


def rec(lei, name, country="US", status="ACTIVE", ra="RA000598", rid="806592"):
    return {
        "id": lei,
        "attributes": {
            "lei": lei,
            "entity": {
                "legalName": {"name": name},
                "legalAddress": {"country": country},
                "registeredAt": {"id": ra},
                "registeredAs": rid,
                "status": status,
            },
            "registration": {"status": "ISSUED"},
        },
    }


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(GLEIFLEI, "min_interval", 0.0)
    monkeypatch.setattr(OpenFIGI, "anon_interval", 0.0)
    monkeypatch.setattr(OpenFIGI, "keyed_interval", 0.0)
    monkeypatch.delenv("OPENFIGI_API_KEY", raising=False)


def http_404(url):
    return urllib.error.HTTPError(url, 404, "Not Found", {}, None)


def fake_gleif(calls):
    def get_json(url, *, timeout=30, headers=None):
        calls.append(url)
        if f"lei-records/{APPLE}" in url and url.endswith("-parent"):
            raise http_404(url)
        if url.endswith(f"lei-records/{APPLE}"):
            return {"data": rec(APPLE, "Apple Inc.")}
        if url.endswith(f"lei-records/{SUB}/direct-parent") or url.endswith(f"lei-records/{SUB}/ultimate-parent"):
            return {"data": rec(PARENT, "Parent Holdings plc", "GB")}
        if url.endswith(f"lei-records/{SUB}"):
            return {"data": rec(SUB, "Sub Co Ltd", "GB")}
        if "lei-records?" in url and "Apple" in url:
            return {"data": [rec(APPLE_FORD, "Apple Ford, Inc."), rec(APPLE, "Apple Inc.")]}
        if "lei-records?" in url:
            return {"data": [rec("0" * 18 + "11", "Something Else Corp")]}
        raise http_404(url)

    return get_json


# --------------------------------------------------------------------------- pure helpers
def test_normalize_name_strips_legal_forms_and_punctuation():
    assert normalize_name("Apple Inc.") == "apple"
    assert normalize_name("The Coca-Cola Company") == "coca cola"
    assert normalize_name("Nestlé S.A.") == "nestle"
    assert normalize_name("AT&T Inc") == "at and t"
    assert normalize_name(None) == "" and normalize_name(float("nan")) == ""


def test_clean_lei_validates_format():
    assert clean_lei(f" {APPLE.lower()} ") == APPLE
    assert clean_lei("TOOSHORT") is None and clean_lei(None) is None and clean_lei(pd.NA) is None


def test_exact_name_match_rejects_fuzzy_hits():
    hits = [rec(APPLE_FORD, "Apple Ford, Inc."), rec("0" * 18 + "11", "APPLE QUEST, INC.")]
    assert pick_exact_name_match("Apple Inc.", hits) == (None, "no_match")
    best, status = pick_exact_name_match("Apple Inc.", [*hits, rec(APPLE, "Apple Inc.")])
    assert status == "name_exact" and best["lei"] == APPLE


def test_exact_name_match_flags_ambiguity_and_prefers_active():
    twin = [rec(APPLE, "Acme Ltd"), rec(APPLE_FORD, "ACME LIMITED")]
    assert pick_exact_name_match("Acme", twin) == (None, "ambiguous")
    lapsed = [rec(APPLE, "Acme Ltd", status="INACTIVE"), rec(APPLE_FORD, "Acme Limited")]
    best, status = pick_exact_name_match("Acme", lapsed)
    assert status == "name_exact" and best["lei"] == APPLE_FORD


def test_parse_gleif_record_and_empty():
    out = parse_gleif_record(rec(APPLE, "Apple Inc."))
    assert out["lei"] == APPLE and out["registry_authority_id"] == "RA000598" and out["registry_entity_id"] == "806592"
    assert parse_gleif_record(None) is None


def test_pick_figi_prefers_primary_common_equity():
    items = [
        {"figi": "F1", "marketSector": "Equity", "securityType2": "Depositary Receipt", "exchCode": "US"},
        {"figi": "F2", "marketSector": "Equity", "securityType2": "Common Stock", "exchCode": "US"},
    ]
    assert pick_figi(items)["figi"] == "F2" and pick_figi([]) is None


# --------------------------------------------------------------------------- GLEIF source
UNIVERSE = pd.DataFrame(
    {
        "firm_id": ["F_APPLE", "F_SUB", "F_NAME", "F_NOPE"],
        "lei": [APPLE, SUB, None, None],
        "name": ["Apple Inc.", None, "Apple Inc.", None],
        "country_iso2": ["US", "GB", "US", None],
    }
)


def test_gleif_registered_scoped_and_open():
    assert {"gleif_lei", "openfigi"} <= set(list_sources())
    g, f = get_source("gleif_lei"), get_source("openfigi")
    assert g.tier == "scoped" and g.meta.redistribution == "open"
    assert f.tier == "scoped" and f.meta.redistribution == "fetch_only"


def test_gleif_fetch_build_writes_spine_and_links(tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(wh_http, "get_json", fake_gleif(calls))
    home = DataHome(tmp_path)
    status = ingest(home, ["gleif_lei"], universe=UNIVERSE)
    assert status == {"gleif_lei": "ok"}

    table = pd.read_parquet(home.processed / "gleif_lei.parquet").set_index("firm_id")
    assert table.loc["F_APPLE", "legal_name"] == "Apple Inc."
    assert pd.isna(table.loc["F_APPLE", "direct_parent_lei"])
    assert table.loc["F_NAME", "lei"] == APPLE and table.loc["F_NAME", "match"] == "name_exact"
    assert table.loc["F_NOPE", "match"] == "no_input" and pd.isna(table.loc["F_NOPE", "lei"])
    assert table.loc["F_SUB", "ultimate_parent_lei"] == PARENT

    firms = home.read_entity("firms").set_index("firm_id")
    assert set(firms.index) == {"F_APPLE", "F_SUB", "F_NAME"}
    assert firms.loc["F_APPLE", "lei"] == APPLE

    links = home.read_entity("entity_links")
    assert set(links["link_source"]) == {"gleif_direct_parent", "gleif_ultimate_parent"}
    assert (links["parent_type"] == "legal_entity").all() and (links["parent_id"] == PARENT).all()
    assert links["as_of_fallback"].all()  # snapshot tree, so point-in-time joins must not trust it silently

    # Catalog provenance covers the entity files as well as the processed table.
    files = home.catalog()["gleif_lei"]["build"]["files"]
    assert any(k.endswith("entities/firms.parquet") for k in files)

    # EntityCrosswalk reads the links like any other.
    df = pd.DataFrame({"firm_id": ["F_SUB"], "year": [2020]})
    resolved, _ = EntityCrosswalk.from_home(home).resolve(
        df, child_col="firm_id", child_type="firm", parent_type="legal_entity", time_col=None, parent_out_col="parent"
    )
    assert PARENT in set(resolved["parent"].dropna())


def test_gleif_cache_makes_rerun_free_and_refresh_refetches(tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(wh_http, "get_json", fake_gleif(calls))
    home = DataHome(tmp_path)
    ingest(home, ["gleif_lei"], universe=UNIVERSE)
    first = len(calls)
    ingest(home, ["gleif_lei"], universe=UNIVERSE)
    assert len(calls) == first
    ingest(home, ["gleif_lei"], universe=UNIVERSE, refresh=True)
    assert len(calls) == 2 * first
    ingest(home, ["gleif_lei"], fetch=False)  # offline build straight from the cache
    assert len(calls) == 2 * first


def test_gleif_upsert_never_overwrites_existing_identifiers(tmp_path, monkeypatch):
    monkeypatch.setattr(wh_http, "get_json", fake_gleif([]))
    home = DataHome(tmp_path)
    home.write_entity("firms", pd.DataFrame({"firm_id": ["F_APPLE"], "lei": ["EXISTING000000000000"], "cik": ["0000320193"]}))
    ingest(home, ["gleif_lei"], universe=UNIVERSE)
    firms = home.read_entity("firms").set_index("firm_id")
    assert firms.loc["F_APPLE", "lei"] == "EXISTING000000000000"
    assert firms.loc["F_APPLE", "cik"] == "0000320193"  # leading zeros survive


def test_gleif_network_failure_saves_progress_and_resumes(tmp_path, monkeypatch):
    calls: list[str] = []
    good = fake_gleif(calls)
    state = {"fail": True}

    def flaky(url, *, timeout=30, headers=None):
        if state["fail"] and f"lei-records/{SUB}" in url:
            raise urllib.error.URLError("boom")
        return good(url, timeout=timeout, headers=headers)

    monkeypatch.setattr(wh_http, "get_json", flaky)
    home = DataHome(tmp_path)
    status = ingest(home, ["gleif_lei"], universe=UNIVERSE)
    assert status["gleif_lei"].startswith("unavailable") and "resume" in status["gleif_lei"]
    cached = (home.raw("gleif_lei") / "lookups.json").read_text(encoding="utf-8")
    assert "F_APPLE" in cached and "F_SUB" not in cached
    state["fail"] = False
    assert ingest(home, ["gleif_lei"], universe=UNIVERSE) == {"gleif_lei": "ok"}


def test_gleif_needs_a_universe(tmp_path):
    home = DataHome(tmp_path)
    assert "--universe" in ingest(home, ["gleif_lei"])["gleif_lei"]
    with pytest.raises(SourceUnavailable):
        get_source("gleif_lei").fetch(home)


# --------------------------------------------------------------------------- OpenFIGI source
FIGI_UNIVERSE = pd.DataFrame(
    {
        "firm_id": ["F1", "F2", "F3"],
        "isin": ["US0378331005", None, None],
        "ticker": ["AAPL", "BP", None],
        "exch_code": [None, "LN", None],
    }
)


def fake_openfigi(posts, key_seen=None):
    def post_json(url, payload, *, timeout=30, headers=None):
        posts.append(payload)
        if key_seen is not None:
            key_seen.append((headers or {}).get("X-OPENFIGI-APIKEY"))
        out = []
        for job in payload:
            if job["idType"] == "ID_ISIN":
                out.append(
                    {
                        "data": [
                            {"figi": "BBG000B9XRY4", "compositeFIGI": "BBG000B9XRY4", "shareClassFIGI": "BBG001S5N8V8",
                             "ticker": "AAPL", "exchCode": "US", "name": "APPLE INC", "marketSector": "Equity",
                             "securityType2": "Common Stock"}
                        ]
                    }
                )
            else:
                out.append({"warning": "No identifier found."})
        return out

    return post_json


def test_openfigi_matches_isin_skips_unmappable_and_records_misses(tmp_path, monkeypatch):
    posts: list = []
    monkeypatch.setattr(wh_http, "post_json", fake_openfigi(posts))
    home = DataHome(tmp_path)
    assert ingest(home, ["openfigi"], universe=FIGI_UNIVERSE) == {"openfigi": "ok"}
    assert len(posts) == 1 and len(posts[0]) == 2  # F3 has neither ISIN nor ticker+exchange
    t = pd.read_parquet(home.processed / "openfigi.parquet").set_index("firm_id")
    assert t.loc["F1", "composite_figi"] == "BBG000B9XRY4" and t.loc["F1", "status"] == "matched"
    assert t.loc["F2", "status"] == "no_match" and t.loc["F3", "status"] == "no_input"
    firms = home.read_entity("firms").set_index("firm_id")
    assert list(firms.index) == ["F1"] and firms.loc["F1", "figi"] == "BBG000B9XRY4"

    ingest(home, ["openfigi"], universe=FIGI_UNIVERSE)
    assert len(posts) == 1  # cached


def test_openfigi_batches_by_key_and_sends_the_key(tmp_path, monkeypatch):
    many = pd.DataFrame({"firm_id": [f"F{i}" for i in range(23)], "isin": [f"US{i:010d}" for i in range(23)]})
    posts, keys = [], []
    monkeypatch.setattr(wh_http, "post_json", fake_openfigi(posts, keys))
    ingest(DataHome(tmp_path / "anon"), ["openfigi"], universe=many)
    assert [len(p) for p in posts] == [10, 10, 3] and set(keys) == {None}

    posts.clear(), keys.clear()
    monkeypatch.setenv("OPENFIGI_API_KEY", "k-test")
    ingest(DataHome(tmp_path / "keyed"), ["openfigi"], universe=many)
    assert [len(p) for p in posts] == [23] and set(keys) == {"k-test"}


def test_openfigi_rate_limit_is_resumable(tmp_path, monkeypatch):
    many = pd.DataFrame({"firm_id": [f"F{i}" for i in range(20)], "isin": [f"US{i:010d}" for i in range(20)]})
    good = fake_openfigi([])
    n = {"calls": 0}

    def limited(url, payload, *, timeout=30, headers=None):
        n["calls"] += 1
        if n["calls"] == 2:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        return good(url, payload, timeout=timeout, headers=headers)

    monkeypatch.setattr(wh_http, "post_json", limited)
    home = DataHome(tmp_path)
    status = ingest(home, ["openfigi"], universe=many)["openfigi"]
    assert "429" in status and "OPENFIGI_API_KEY" in status
    assert ingest(home, ["openfigi"], universe=many) == {"openfigi": "ok"}
    assert len(pd.read_parquet(home.processed / "openfigi.parquet")) == 20


def test_spine_sources_use_existing_firm_spine_when_no_universe(tmp_path, monkeypatch):
    posts: list = []
    monkeypatch.setattr(wh_http, "post_json", fake_openfigi(posts))
    home = DataHome(tmp_path)
    home.write_entity("firms", pd.DataFrame({"firm_id": ["F1"], "isin": ["US0378331005"]}))
    assert get_source("openfigi").target_universe(home) is not None
    get_source("openfigi").fetch(home)
    assert len(posts) == 1


# --------------------------------------------------------------------------- Wikidata source
from causaterra.warehouse.wikidata import (  # noqa: E402
    WikidataFinancials,
    build_query,
    clean_isin,
    parse_bindings,
)


def binding(id_, year, val, qid="Q4917", cur="USD"):
    b = {
        "id": {"value": id_},
        "year": {"value": str(year)},
        "val": {"value": str(val)},
        "unit": {"value": f"http://www.wikidata.org/entity/{qid}"},
    }
    if cur:
        b["cur"] = {"value": cur}
    return b


def fake_sparql(queries, answers):
    """`answers[(id_property, metric_property)]` -> list of bindings; records every query."""
    import re
    import urllib.parse

    def get_json(url, *, timeout=30, headers=None):
        assert (headers or {}).get("Accept") == "application/sparql-results+json"
        q = urllib.parse.unquote(url.split("query=", 1)[1])
        queries.append(q)
        idp = re.search(r"wdt:(P\d+)", q).group(1)
        met = re.search(r"\?item p:(P\d+)", q).group(1)
        ids = set(re.findall(r'"([A-Z0-9]+)"', q))
        rows = [b for b in answers.get((idp, met), []) if b["id"]["value"] in ids]
        return {"results": {"bindings": rows}}

    return get_json


WD_UNIVERSE = pd.DataFrame(
    {
        "firm_id": ["F_APPLE", "F_VOD", "F_NONE"],
        "lei": [APPLE, "213800TB53ELEUKM7Q61", None],
        "isin": ["US0378331005", None, "not-an-isin"],
    }
)


@pytest.fixture
def wd_fast(monkeypatch):
    monkeypatch.setattr(WikidataFinancials, "min_interval", 0.0)
    monkeypatch.setattr(WikidataFinancials, "retry_cap", 0.0)


def test_wikidata_helpers():
    assert clean_isin(" us0378331005 ") == "US0378331005" and clean_isin("bad") is None
    q = build_query("P1278", "P2403", [APPLE], 2018, 2022)
    assert "wdt:P1278" in q and "psv:P2403" in q and "wikibase:quantityUnit" in q and "2018" in q
    with pytest.raises(ValueError):
        build_query("P1278", "P2403", ['X" } DROP'], 2018, 2022)
    rows = parse_bindings({"results": {"bindings": [binding(APPLE, 2020, 1.5e9), {"id": {"value": "x"}}]}})
    assert rows == [{"id": APPLE, "year": 2020, "value": 1.5e9, "unit_qid": "Q4917", "currency": "USD"}]


def test_wikidata_registered_scoped_open():
    s = get_source("wikidata_financials")
    assert s.tier == "scoped" and s.meta.redistribution == "open" and s.licence == "CC0-1.0"


def test_wikidata_keeps_currency_collapses_duplicates_and_blanks_conflicts(tmp_path, monkeypatch, wd_fast):
    ta = ("P1278", "P2403")  # total assets via LEI
    answers = {
        ta: [binding(APPLE, 2020, 100.0), binding(APPLE, 2021, 110.0), binding("213800TB53ELEUKM7Q61", 2021, 50.0, "Q4916", "EUR")],
        ("P946", "P2403"): [binding("US0378331005", 2020, 100.0)],  # same fact via ISIN: counted once
        ("P1278", "P2139"): [binding(APPLE, 2021, 90.0), binding(APPLE, 2021, 95.0)],  # conflict
        ("P1278", "P2295"): [binding(APPLE, 2021, 7.0, "Q4917", None)],  # unit with no ISO code
    }
    queries: list[str] = []
    monkeypatch.setattr(wh_http, "get_json", fake_sparql(queries, answers))
    home = DataHome(tmp_path)
    assert ingest(home, ["wikidata_financials"], universe=WD_UNIVERSE) == {"wikidata_financials": "ok"}

    t = pd.read_parquet(home.processed / "wikidata_financials.parquet")
    a = t[(t.firm_id == "F_APPLE") & (t.metric == "total_assets")].set_index("year")
    assert a.loc[2020, "value"] == 100.0 and a.loc[2020, "n_values"] == 1 and a.loc[2020, "id_types"] == "isin,lei"
    assert a.loc[2021, "currency"] == "USD" and a.loc[2021, "unit_qid"] == "Q4917"
    vod = t[t.firm_id == "F_VOD"].iloc[0]
    assert vod["currency"] == "EUR" and vod["value"] == 50.0
    conflict = t[(t.metric == "total_revenue")].iloc[0]
    assert conflict["n_values"] == 2 and np.isnan(conflict["value"])
    nocur = t[t.metric == "net_income"].iloc[0]
    assert pd.isna(nocur["currency"]) and nocur["value"] == 7.0
    assert "F_NONE" not in set(t.firm_id)
    # 2 valid LEIs + 1 valid ISIN, one batch each id type per metric = 3 metrics * 2 id types.
    assert len(queries) == 6


def test_wikidata_cache_resume_and_refresh(tmp_path, monkeypatch, wd_fast):
    queries: list[str] = []
    monkeypatch.setattr(wh_http, "get_json", fake_sparql(queries, {}))
    home = DataHome(tmp_path)
    ingest(home, ["wikidata_financials"], universe=WD_UNIVERSE)
    n = len(queries)
    ingest(home, ["wikidata_financials"], universe=WD_UNIVERSE)
    assert len(queries) == n
    ingest(home, ["wikidata_financials"], universe=WD_UNIVERSE, refresh=True)
    assert len(queries) == 2 * n
    assert len(pd.read_parquet(home.processed / "wikidata_financials.parquet")) == 0  # empty but well-formed


def test_wikidata_http_error_is_reported_not_swallowed_and_resumes(tmp_path, monkeypatch, wd_fast):
    queries: list[str] = []
    good = fake_sparql(queries, {})
    state = {"fail": True}

    def flaky(url, *, timeout=30, headers=None):
        if state["fail"] and len(queries) >= 2:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        return good(url, timeout=timeout, headers=headers)

    monkeypatch.setattr(wh_http, "get_json", flaky)
    home = DataHome(tmp_path)
    status = ingest(home, ["wikidata_financials"], universe=WD_UNIVERSE)["wikidata_financials"]
    assert status.startswith("unavailable") and "429" in status  # reported, not silently returned as "no data"
    state["fail"] = False
    assert ingest(home, ["wikidata_financials"], universe=WD_UNIVERSE) == {"wikidata_financials": "ok"}


def test_wikidata_needs_identifiers(tmp_path, monkeypatch, wd_fast):
    monkeypatch.setattr(wh_http, "get_json", fake_sparql([], {}))
    uni = pd.DataFrame({"firm_id": ["A"], "name": ["No ids Ltd"]})
    status = ingest(DataHome(tmp_path), ["wikidata_financials"], universe=uni)["wikidata_financials"]
    assert status.startswith("unavailable") and "lei or isin" in status


def test_wikidata_retries_429_then_succeeds(tmp_path, monkeypatch, wd_fast):
    good = fake_sparql([], {})
    seen = {"n": 0}

    def once_limited(url, *, timeout=30, headers=None):
        seen["n"] += 1
        if seen["n"] == 1:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After": "1"}, None)
        return good(url, timeout=timeout, headers=headers)

    monkeypatch.setattr(wh_http, "get_json", once_limited)
    monkeypatch.setattr(WikidataFinancials, "retry_cap", 5.0)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert ingest(DataHome(tmp_path), ["wikidata_financials"], universe=WD_UNIVERSE) == {"wikidata_financials": "ok"}
    assert seen["n"] == 7  # 6 queries + 1 retried


def test_wikidata_long_penalty_gives_up_at_once_and_says_how_long(tmp_path, monkeypatch, wd_fast):
    seen = {"n": 0}

    def penalised(url, *, timeout=30, headers=None):
        seen["n"] += 1
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After": "1000"}, None)

    monkeypatch.setattr(wh_http, "get_json", penalised)
    monkeypatch.setattr(WikidataFinancials, "retry_cap", 60.0)
    status = ingest(DataHome(tmp_path), ["wikidata_financials"], universe=WD_UNIVERSE)["wikidata_financials"]
    assert seen["n"] == 1 and "1000s" in status
