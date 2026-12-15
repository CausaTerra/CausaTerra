"""
Step 5b: `osi_emissions`. Network mocked. Shapes follow SP10 script 10, which read the live Open Sustainability Index API
(`/v1/companies?limit=` -> `{"data": [...]}`, `/v1/companies/{slug}` -> `{"data": {"emissions": [...]}}`); not yet run live
by CausaTerra, because no personal OSI key is available (see the development record).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse

import pandas as pd
import pytest

from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse import http as wh_http
from causaterra.warehouse import osi
from causaterra.warehouse.osi import OSIEmissions, match_osi, parse_company

KEY = "osi-key-abcdef-123456"
LISTING = [
    {"slug": "bp", "company_name": "BP p.l.c.", "lei": "213800LH1BZ3DI6G7601"},
    {"slug": "apple", "company_name": "Apple Inc.", "updated_at": "2025-01-01"},
    {"slug": "twin-a", "company_name": "Twin Co"},
    {"slug": "twin-b", "company_name": "Twin Co Ltd"},
]


def record(**over):
    em = {"year": 2022, "scope_1": 10.0, "scope_2_location_based": 5.0, "scope_2_market_based": 4.0, "total_scope_3": None,
          "cat_1": 100.0, "cat_3": "50", "cat_4": "bad", "ghg_standard": "GHG Protocol", "source_emission_link": "https://example.org/r.pdf", **over}
    return {"data": {"slug": "x", "lei": "213800LH1BZ3DI6G7601", "emissions": [em, {"year": None, "scope_1": 1}, {"year": 2021, "scope_1": 0, "scope_2": 7.0}]}}


# ----------------------------------------------------------------------------- pure functions
def test_parse_company_values_categories_and_fallbacks():
    panel, cats = parse_company(record())
    assert [p["year"] for p in panel] == [2022, 2021]  # the row with no year is skipped
    p = panel[0]
    assert (p["osi_scope1"], p["osi_scope2_lb"], p["osi_scope2_mb"]) == (10.0, 5.0, 4.0)
    assert p["osi_scope3"] == 150.0 and p["osi_n_cats"] == 2  # total missing -> sum of the parsable categories; "bad" ignored
    assert p["osi_source_url"] == "https://example.org/r.pdf" and p["lei"] == "213800LH1BZ3DI6G7601"
    assert [(c["cat_num"], c["emissions_tco2e"]) for c in cats] == [(1, 100.0), (3, 50.0)]
    assert parse_company(record(total_scope_3=999.0))[0][0]["osi_scope3"] == 999.0  # a reported total wins


def test_reported_zero_is_kept_and_scope2_falls_back_only_when_missing():
    panel, _ = parse_company(record(scope_2_location_based=0))
    assert panel[0]["osi_scope2_lb"] == 0.0  # SP10's `or` would have replaced this 0 by scope_2
    assert panel[1]["osi_scope1"] == 0.0 and panel[1]["osi_scope2_lb"] == 7.0 and panel[1]["osi_scope3"] is None
    assert parse_company({}) == ([], []) and parse_company({"data": {"emissions": None}}) == ([], [])


def test_match_lei_then_exact_name_never_substring():
    uni = pd.DataFrame({"firm_id": ["a", "b", "c", "d", "e"], "lei": ["213800LH1BZ3DI6G7601", None, None, None, None],
                        "name": [None, "Apple", "Twin Co", "Appl", "Zzz"]})
    cw = match_osi(uni, LISTING).set_index("firm_id")
    assert cw.loc["a", "match"] == "lei" and cw.loc["a", "osi_slug"] == "bp"
    assert cw.loc["b", "match"] == "name_exact" and cw.loc["b", "osi_slug"] == "apple"
    assert cw.loc["c", "match"] == "ambiguous" and pd.isna(cw.loc["c", "osi_slug"])  # "Twin Co" and "Twin Co Ltd" normalise alike: no guess
    assert cw.loc["d", "match"] == "unmatched" and cw.loc["e", "match"] == "unmatched"  # no substring match


# ----------------------------------------------------------------------------- source
UNIVERSE = pd.DataFrame({"firm_id": ["BP", "APPLE", "NOBODY"], "lei": ["213800LH1BZ3DI6G7601", None, None], "name": [None, "Apple Inc", "Zzz Unknown"]})


class Server:
    def __init__(self):
        self.calls: list[str] = []
        self.listing = [dict(c) for c in LISTING]
        self.fail_at: int | None = None
        self.fail_code = 429

    def get(self, url, *, timeout=60, headers=None):
        self.calls.append(url)
        if self.fail_at is not None and len(self.calls) >= self.fail_at:
            raise urllib.error.HTTPError(url, self.fail_code, "x", {}, None)
        parts = urllib.parse.urlsplit(url)
        assert urllib.parse.parse_qs(parts.query)["api-key"] == [KEY]
        if parts.path.endswith("/companies"):
            assert urllib.parse.parse_qs(parts.query)["limit"] == [str(osi.LIMIT)]
            return json.dumps({"data": self.listing}).encode()
        return json.dumps(record()).encode()

    def record_calls(self):
        return [c for c in self.calls if "/companies/" in c]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(OSIEmissions, "min_interval", 0.0)
    monkeypatch.setenv("OSI_API_KEY", KEY)


def run(home, srv, monkeypatch, **kw):
    monkeypatch.setattr(wh_http, "get_bytes", srv.get)
    return ingest(home, ["osi_emissions"], universe=kw.pop("universe", UNIVERSE), **kw)["osi_emissions"]


def test_registered_scoped_open_with_a_personal_key():
    from causaterra.warehouse import get_source

    s = get_source("osi_emissions")
    assert s.tier == "scoped" and s.meta.redistribution == "open" and "CC BY-SA 4.0" in s.meta.licence and s.credentials == ("OSI_API_KEY",)


def test_no_key_is_unavailable_and_requests_nothing_not_even_the_demo_key(tmp_path, monkeypatch):
    monkeypatch.delenv("OSI_API_KEY")
    srv = Server()
    status = run(DataHome(tmp_path), srv, monkeypatch)
    assert status.startswith("unavailable") and "OSI_API_KEY" in status and srv.calls == []


def test_full_run_tables_no_key_on_disk_and_spine_untouched(tmp_path, monkeypatch):
    home, srv = DataHome(tmp_path), Server()
    assert run(home, srv, monkeypatch) == "ok"
    assert len(srv.record_calls()) == 2  # BP by LEI, Apple by name; NOBODY unmatched
    cw = pd.read_parquet(home.processed / "osi_emissions_crosswalk.parquet").set_index("firm_id")
    assert cw.loc["BP", "match"] == "lei" and cw.loc["APPLE", "match"] == "name_exact" and cw.loc["NOBODY", "history_status"] == "unmatched"
    assert cw.loc["BP", "history_status"] == "ok" and bool(cw["listing_complete"].all())
    panel = pd.read_parquet(home.processed / "osi_emissions_panel.parquet")
    assert set(panel["firm_id"]) == {"BP", "APPLE"} and set(panel["year"]) == {2021, 2022} and len(panel) == 4
    cats = pd.read_parquet(home.processed / "osi_emissions_scope3.parquet")
    assert len(cats) == 4 and set(cats["cat_num"]) == {1, 3}
    assert not home.entity_path("firms").exists()
    blob = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in home.root.rglob("*") if p.suffix in {".json", ".csv"})
    assert KEY not in blob


def test_a_list_that_fills_the_request_limit_is_reported_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(osi, "LIMIT", 4)  # the fixture list has exactly four companies
    home = DataHome(tmp_path)
    assert run(home, Server(), monkeypatch) == "ok"
    assert not pd.read_parquet(home.processed / "osi_emissions_crosswalk.parquet")["listing_complete"].any()


def test_second_run_reads_only_the_list_and_a_changed_stamp_refetches_that_company(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    again = Server()
    assert run(home, again, monkeypatch) == "ok" and again.record_calls() == [] and len(again.calls) == 1
    changed = Server()
    changed.listing[1]["updated_at"] = "2026-06-01"
    assert run(home, changed, monkeypatch) == "ok"
    assert [c.split("/companies/")[1].split("?")[0] for c in changed.record_calls()] == ["apple"]
    forced = Server()
    assert run(home, forced, monkeypatch, refresh=True) == "ok" and len(forced.record_calls()) == 2


@pytest.mark.parametrize("code", [429, 402, 500])
def test_http_error_stops_with_progress_saved_and_next_run_resumes_without_leaking_the_key(tmp_path, monkeypatch, code):
    home = DataHome(tmp_path)
    first = Server()
    first.fail_at, first.fail_code = 3, code  # the list, the record of apple (slugs run in order), then refused on bp
    status = run(home, first, monkeypatch)
    assert status.startswith("unavailable") and str(code) in status and "1 new records saved" in status and "re-run" in status
    assert KEY not in status and "api-key" not in status
    raw = home.raw("osi_emissions")
    assert [p.name for p in (raw / "history").glob("*.gz")] == ["apple.json.gz"]
    second = Server()
    assert run(home, second, monkeypatch) == "ok"
    assert [c.split("/companies/")[1].split("?")[0] for c in second.record_calls()] == ["bp"]
    assert set(pd.read_parquet(home.processed / "osi_emissions_panel.parquet")["firm_id"]) == {"BP", "APPLE"}


def test_malformed_list_is_reported_not_crashed(tmp_path, monkeypatch):
    srv = Server()
    srv.get = lambda url, *, timeout=60, headers=None: b"<html>blocked</html>"  # type: ignore[method-assign]
    status = run(DataHome(tmp_path), srv, monkeypatch)
    assert status.startswith("unavailable") and "unexpected" in status


def test_offline_build(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    (home.processed / "osi_emissions_panel.parquet").unlink()
    assert ingest(home, ["osi_emissions"], fetch=False) == {"osi_emissions": "ok"} and (home.processed / "osi_emissions_panel.parquet").exists()
