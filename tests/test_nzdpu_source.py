"""
Step 5b: `nzdpu_emissions`. Network mocked; shapes follow the live NZDPU API (checked 2026-12-15): `/token` form login,
`/coverage/companies` pages of `{company_id: record}` items, `/coverage/companies/{id}/history`.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse

import pandas as pd
import pytest

from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse import http as wh_http
from causaterra.warehouse import nzdpu as nz
from causaterra.warehouse.nzdpu import NZDPUEmissions, match_nzdpu, parse_history, spend_share

EMAIL, PW, TOKEN = "someone@example.org", "p4ssw0rd-secret", "tok-abcdef-123456"


def meth(kind, perc=None, k=1):
    d = {f"s3_ghgp_c{k}_emissions_method_type": kind}
    if perc is not None:
        d[f"s3_ghgp_c{k}_emissions_method_perc"] = perc
    return d


# ----------------------------------------------------------------------------- spend share (ported from SP10)
@pytest.mark.parametrize(
    "methods,prim,expected",
    [
        ([meth("Spend-based method", 60), meth("Hybrid method", 20), meth("Average-data method", 20)], None, (0.7, 0.6, 0.8)),  # explicit percentages
        ([meth("Spend-based method")], None, (1.0, 1.0, 1.0)),
        ([meth("Hybrid method")], 25.0, (0.375, 0.0, 0.75)),  # remaining share 0.75 after 25% primary data
        ([meth("Spend-based method"), meth("Supplier-specific method")], 0.0, (0.5, 0.0, 1.0)),
        ([meth("Average-data method")], None, (0.0, 0.0, 0.0)),
        ([meth("Something else entirely")], None, (None, None, None)),
        ([meth("—")], None, (None, None, None)),
        ([], None, (None, None, None)),
        (None, None, (None, None, None)),
        ("not a list", None, (None, None, None)),
    ],
)
def test_spend_share_cases(methods, prim, expected):
    got = spend_share(methods, prim)
    assert tuple(None if g is None else round(g, 6) for g in got) == expected


def test_clean_values_treat_em_dash_as_missing_not_zero():
    assert nz.clean_num("—") is None and nz.clean_num("") is None and nz.clean_num(None) is None and nz.clean_num("N/A") is None
    assert nz.clean_num("0") == 0.0 and nz.clean_num(12) == 12.0 and nz.clean_num("abc") is None
    assert nz.clean_text("—") is None and nz.clean_text("Limited") == "Limited"


# ----------------------------------------------------------------------------- matching
COMPANIES = {
    "10": {"company_id": 10, "company_name": "BP p.l.c.", "lei": "213800LH1BZ3DI6G7601", "jurisdiction": "United Kingdom", "sics_industry": "Oil & Gas", "last_updated_on": "2025-01-01"},
    "11": {"company_id": 11, "company_name": "Apple Inc.", "lei": "HWUPKR0MPOU8FGXBT394", "jurisdiction": "United States", "sics_industry": "Hardware", "last_updated_on": "2025-01-01"},
    "12": {"company_id": 12, "company_name": "Twin Co", "lei": "TWIN0000000000000001", "jurisdiction": "France", "sics_industry": "x", "last_updated_on": "2025-01-01"},
    "13": {"company_id": 13, "company_name": "Twin Co Ltd", "lei": "TWIN0000000000000002", "jurisdiction": "France", "sics_industry": "x", "last_updated_on": "2025-01-01"},
}


def test_placeholder_lei_is_ignored_not_treated_as_a_shared_identifier():
    comps = {"1": {"company_id": 1, "company_name": "Alpha Corp", "lei": "—"}, "2": {"company_id": 2, "company_name": "Beta Corp", "lei": "—"},
             "3": {"company_id": 3, "company_name": "Gamma Corp", "lei": "213800LH1BZ3DI6G7601"}}
    uni = pd.DataFrame({"firm_id": ["a", "b", "c"], "lei": ["—", None, "213800LH1BZ3DI6G7601"], "name": ["Alpha", "Beta Corp", None]})
    cw = match_nzdpu(uni, comps).set_index("firm_id")
    assert cw.loc["a", "match"] == "name_exact" and cw.loc["a", "nzdpu_company_id"] == 1  # "—" is not an LEI, so fall to the name
    assert cw.loc["b", "match"] == "name_exact" and cw.loc["b", "nzdpu_company_id"] == 2
    assert cw.loc["c", "match"] == "lei" and cw.loc["c", "nzdpu_company_id"] == 3


def test_match_lei_then_exact_name_never_substring():
    uni = pd.DataFrame({"firm_id": ["a", "b", "c", "d", "e"],
                        "lei": ["213800lh1bz3di6g7601", None, None, None, None],
                        "name": [None, "Apple", "Twin Co", "App", "Nothing here"]})
    cw = match_nzdpu(uni, COMPANIES).set_index("firm_id")
    assert cw.loc["a", "match"] == "lei" and cw.loc["a", "nzdpu_company_id"] == 10
    assert cw.loc["b", "match"] == "name_exact" and cw.loc["b", "nzdpu_company_id"] == 11  # "Apple" == "Apple Inc." once legal forms are dropped
    assert cw.loc["c", "match"] == "ambiguous" and pd.isna(cw.loc["c", "nzdpu_company_id"])  # "Twin Co" and "Twin Co Ltd" normalise alike
    assert cw.loc["d", "match"] == "unmatched"  # "App" is a substring of "Apple", which SP10 would have accepted
    assert cw.loc["e", "match"] == "unmatched"


# ----------------------------------------------------------------------------- history parsing
def history(units=None, revision=1):
    vals = {
        "reporting_year": 2022, "filing_year": 2023, "date_start_reporting_year": "2022-01-01T00:00:00", "date_end_reporting_year": "2022-12-31T00:00:00",
        "total_s1_emissions_ghg": 22.5, "total_s2_lb_emissions_ghg": "66.8", "total_s2_mb_emissions_ghg": "—", "total_s3_emissions_ghg": 300.0,
        "verif_emissions_dict": [{"verif_emissions_provider": "Deloitte", "verif_emissions_standard": "ISAE 3000", "verif_emissions_level_of_assurance": "Limited assurance",
                                 "verif_emissions_cvg_scope": "Scope 1; Scope 2", "perc_s1_emissions_verif": 100, "perc_s2_emissions_verif": "—", "perc_s3_emissions_verif": 40},
                                {"verif_emissions_provider": "Second"}],
    }
    for k, (rel, em, prim, methods) in {1: ("Relevant", 200.0, 10.0, [meth("Spend-based method", k=1)]),
                                         2: ("Relevant, calculated", 100.0, 0.0, [meth("Average-data method", k=2)]),
                                         3: ("Not relevant, explanation provided", "—", "—", [meth("—", k=3)]),
                                         4: ("—", "—", "—", [])}.items():
        vals[f"s3_ghgp_c{k}_emissions_relevancy"] = rel
        vals[f"total_s3_ghgp_c{k}_emissions_ghg"] = em
        vals[f"s3_ghgp_c{k}_emissions_primary_data"] = prim
        vals[f"s3_ghgp_c{k}_emissions_method_dict"] = methods
    return {"company_id": 10, "history": [{"reporting_year": 2022, "submission": {"disclosure_source": "CDP Climate Change 2023", "revision": revision,
                                                                                   "status": "active", "units": units or {"a": None}, "values": vals}}]}


def test_parse_history_panel_categories_assurance_and_weights():
    panel, cats = parse_history(history())
    p = panel[0]
    assert (p["s1_ghg"], p["s2_lb_ghg"], p["s2_mb_ghg"], p["s3_ghg"]) == (22.5, 66.8, None, 300.0)  # em dash stays missing
    assert (p["assur_provider"], p["assur_level"], p["assur_s1_pct"], p["assur_s2_pct"], p["assur_s3_pct"], p["n_verif_entries"]) == ("Deloitte", "Limited assurance", 100.0, None, 40.0, 2)
    assert p["disclosure_source"] == "CDP Climate Change 2023" and p["revision"] == 1 and p["period_end"].startswith("2022-12-31") and p["units_raw"] is None
    assert (p["n_cats_relevant"], p["n_cats_not_relevant"]) == (2, 1)
    # emission-weighted: category 1 spend-based (1.0, 200), category 2 average-data (0.0, 100) -> 200/300
    assert round(p["spend_share_base"], 6) == round(200 / 300, 6) and round(p["spend_share_lb"], 6) == round(200 / 300, 6)
    assert [c["category"] for c in cats] == [1, 2, 3] and cats[2]["relevancy"].startswith("Not relevant") and cats[0]["method_types"] == "Spend-based method"


def test_units_kept_when_present_and_revisions_not_collapsed():
    h = history(units={"total_s1_emissions_ghg": "tCO2e", "x": None})
    h["history"].append({"reporting_year": 2022, "submission": {**h["history"][0]["submission"], "revision": 2}})
    panel, _ = parse_history(h)
    assert [p["revision"] for p in panel] == [1, 2] and json.loads(panel[0]["units_raw"]) == {"total_s1_emissions_ghg": "tCO2e"}
    assert parse_history({}) == ([], []) and parse_history({"history": [{"submission": None}]})[0][0]["s1_ghg"] is None


# ----------------------------------------------------------------------------- source
UNIVERSE = pd.DataFrame({"firm_id": ["BP", "APPLE", "NOBODY"], "lei": ["213800LH1BZ3DI6G7601", None, None], "name": [None, "Apple Inc", "Zzz Unknown"]})


class Server:
    def __init__(self):
        self.calls: list[str] = []
        self.logins = 0
        self.companies = {k: dict(v) for k, v in COMPANIES.items()}
        self.fail_at: int | None = None
        self.fail_code = 429
        self.expire_once = False

    def login(self, url, fields, *, timeout=30, headers=None):
        self.logins += 1
        assert fields == {"username": EMAIL, "password": PW}
        return {"access_token": TOKEN, "refresh_token": "r", "token_type": "bearer"}

    def get(self, url, *, timeout=60, headers=None):
        self.calls.append(url)
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        if self.expire_once:
            self.expire_once = False
            raise urllib.error.HTTPError(url, 401, "expired", {}, None)
        if self.fail_at is not None and len(self.calls) >= self.fail_at:
            raise urllib.error.HTTPError(url, self.fail_code, "x", {}, None)
        parts = urllib.parse.urlsplit(url)
        if parts.path.endswith("/coverage/companies"):
            q = urllib.parse.parse_qs(parts.query)
            start, lim = int(q["start"][0]), int(q["limit"][0])
            items = [{k: v} for k, v in sorted(self.companies.items())]
            return json.dumps({"start": start, "end": start + lim, "total": len(items), "items": items[start : start + lim]}).encode()
        cid = parts.path.split("/")[-2]
        return json.dumps(history()).encode() if cid in self.companies else (_ for _ in ()).throw(urllib.error.HTTPError(url, 404, "nf", {}, None))

    def history_calls(self):
        return [c for c in self.calls if c.endswith("/history")]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(NZDPUEmissions, "min_interval", 0.0)
    monkeypatch.setattr(nz, "PAGE", 2)
    monkeypatch.setattr(NZDPUEmissions, "save_every", 1)
    monkeypatch.setenv("NZDPU_EMAIL", EMAIL)
    monkeypatch.setenv("NZDPU_PASSWORD", PW)
    monkeypatch.delenv("NZDPU_TOKEN", raising=False)


def run(home, srv, monkeypatch, **kw):
    monkeypatch.setattr(wh_http, "post_form", srv.login)
    monkeypatch.setattr(wh_http, "get_bytes", srv.get)
    return ingest(home, ["nzdpu_emissions"], universe=kw.pop("universe", UNIVERSE), **kw)["nzdpu_emissions"]


def test_registered_scoped_fetch_only():
    from causaterra.warehouse import get_source

    s = get_source("nzdpu_emissions")
    assert s.tier == "scoped" and s.meta.redistribution == "fetch_only"


def test_no_credentials_is_unavailable_and_requests_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("NZDPU_EMAIL")
    srv = Server()
    status = run(DataHome(tmp_path), srv, monkeypatch)
    assert status.startswith("unavailable") and "NZDPU_TOKEN" in status and srv.calls == [] and srv.logins == 0


def test_full_run_tables_no_secrets_on_disk_and_spine_untouched(tmp_path, monkeypatch):
    home, srv = DataHome(tmp_path), Server()
    assert run(home, srv, monkeypatch) == "ok"
    assert srv.logins == 1 and len(srv.history_calls()) == 2  # BP by LEI, Apple by name; NOBODY unmatched
    cw = pd.read_parquet(home.processed / "nzdpu_emissions_crosswalk.parquet").set_index("firm_id")
    assert cw.loc["BP", "match"] == "lei" and cw.loc["APPLE", "match"] == "name_exact" and cw.loc["NOBODY", "match"] == "unmatched"
    assert cw.loc["BP", "history_status"] == "ok" and cw.loc["NOBODY", "history_status"] == "unmatched"
    panel = pd.read_parquet(home.processed / "nzdpu_emissions_panel.parquet")
    assert set(panel["firm_id"]) == {"BP", "APPLE"} and (panel["s1_ghg"] == 22.5).all() and set(panel["assur_provider"]) == {"Deloitte"}
    cats = pd.read_parquet(home.processed / "nzdpu_emissions_scope3.parquet")
    assert len(cats) == 6 and set(cats["category"]) == {1, 2, 3}
    assert not home.entity_path("firms").exists()
    blob = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in home.root.rglob("*") if p.suffix in {".json", ".csv"})
    assert EMAIL not in blob and PW not in blob and TOKEN not in blob


def test_token_in_environment_skips_login(tmp_path, monkeypatch):
    monkeypatch.delenv("NZDPU_EMAIL")
    monkeypatch.delenv("NZDPU_PASSWORD")
    monkeypatch.setenv("NZDPU_TOKEN", f"Bearer {TOKEN}")
    srv = Server()
    assert run(DataHome(tmp_path), srv, monkeypatch) == "ok" and srv.logins == 0


def test_second_run_only_reads_the_company_list_and_changed_company_is_refetched(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    again = Server()
    assert run(home, again, monkeypatch) == "ok" and again.history_calls() == [] and len(again.calls) == 2  # two list pages
    changed = Server()
    changed.companies["11"]["last_updated_on"] = "2026-06-01"
    assert run(home, changed, monkeypatch) == "ok"
    assert [c.split("/")[-2] for c in changed.history_calls()] == ["11"]


def test_rate_limit_stops_with_progress_saved_and_next_run_resumes(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    first = Server()
    first.fail_at = 4  # list page 1, list page 2, history of company 10, then refused on company 11
    status = run(home, first, monkeypatch)
    assert status.startswith("unavailable") and "429" in status and "1 new histories saved" in status and "re-run" in status
    assert TOKEN not in status and PW not in status
    raw = home.raw("nzdpu_emissions")
    assert [p.name for p in (raw / "history").glob("*.gz")] == ["10.json.gz"]
    second = Server()
    assert run(home, second, monkeypatch) == "ok"
    assert [c.split("/")[-2] for c in second.history_calls()] == ["11"]  # company 10 is not downloaded again
    assert set(pd.read_parquet(home.processed / "nzdpu_emissions_panel.parquet")["firm_id"]) == {"BP", "APPLE"}


def test_lapsed_token_is_renewed_once_then_continues(tmp_path, monkeypatch):
    srv = Server()
    srv.expire_once = True
    assert run(DataHome(tmp_path), srv, monkeypatch) == "ok" and srv.logins == 2


def test_offline_build(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    (home.processed / "nzdpu_emissions_panel.parquet").unlink()
    assert ingest(home, ["nzdpu_emissions"], fetch=False) == {"nzdpu_emissions": "ok"} and (home.processed / "nzdpu_emissions_panel.parquet").exists()
