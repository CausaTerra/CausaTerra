"""
Step 5b: `wikirate_answers`. Network mocked; shapes follow the live WikiRate REST API v1 (checked 2026-12-15).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse

import pandas as pd
import pytest

from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse import http as wh_http
from causaterra.warehouse import wikirate as wr
from causaterra.warehouse.wikirate import WikiRateAnswers, flatten_answer, parse_identifiers

TOKEN, PUB = "wr_secrettoken0123456789", "pub-key-abcdef"
LIC = {"id": 1, "name": "Creative Commons Attribution 4.0 International", "abbreviation": "CC BY 4.0"}


def answer(i, company, metric, value="Limited assurance", year=2024, updated="2025-05-15T19:57:34+00:00"):
    return {"id": str(i), "company_id": str(company), "company": f"Co {company}", "metric_id": str(metric), "metric_name": "Level of\nassurance",
            "metric_designer": "Wikirate International e.V.", "value": value, "value_numeric": None, "unit": None, "value_type": "category",
            "year": str(year), "sources": [{"id": 9, "name": "Annual Report 2024", "description": "<p>x</p>"}], "license": LIC, "updated_at": updated}


COMPANIES = {
    1: {"id": 1, "name": "BP plc.", "headquarters": {"country_code": "GB", "name": "United Kingdom"}, "website": "https://bp.com", "updated_at": "2026-01-01",
        "company_identifiers": {"wikidata": "Q152057", "open_corporates_id": "00102498", "sec_central_index_key": "313807",
                                "legal_entity_identifier": "213800lh1bz3dI6g760", "international_security_identification_number": ["GB0007980591", "DE0008618737"],
                                "ticker": "BP"}},
    2: {"id": 2, "name": "Solar A/S", "headquarters": None, "website": None, "updated_at": "2026-01-01", "company_identifiers": {}},
    3: {"id": 3, "name": "Third", "headquarters": {"country_code": "DE"}, "website": None, "updated_at": "2026-01-01", "company_identifiers": None},
}


class Server:
    def __init__(self):
        self.data = {
            101: [answer(i, 1 + i % 3, 101) for i in range(1, 6)],  # 5 answers
            202: [answer(i, 1, 202, value="Yes", year=2020) for i in range(10, 13)],  # 3 answers
        }
        self.calls: list[tuple[str, dict]] = []
        self.headers: list[dict] = []
        self.fail_at: int | None = None
        self.fail_code = 429
        self.html = False

    def __call__(self, url, *, timeout=60, headers=None):
        parts = urllib.parse.urlsplit(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}
        table = parts.path.rsplit("/", 1)[-1]
        self.calls.append((table, q))
        self.headers.append(dict(headers or {}))
        if self.html:
            return b"<html>Just a moment...</html>", {}
        if self.fail_at is not None and len(self.calls) >= self.fail_at:
            raise urllib.error.HTTPError(url, self.fail_code, "x", {}, None)
        if table == "v1_metrics":
            ids = [int(x) for x in q["id"][4:-1].split(",")]
            return json.dumps([{"id": m, "metric_name": f"Metric {m}\n", "metric_designer": "D", "value_type": "category", "unit": None} for m in ids]).encode(), {}
        if table == "v1_answers":
            mid = int(q["metric_id"][3:])
            rows = sorted(self.data[mid], key=lambda r: int(r["id"]))
            if q["select"] == "updated_at":
                newest = max((r["updated_at"] for r in rows), default=None)
                return json.dumps([{"updated_at": newest}] if rows else []).encode(), {"content-range": f"0-0/{len(rows)}"}
            off, lim = int(q["offset"]), int(q["limit"])
            return json.dumps(rows[off : off + lim]).encode(), {}
        if table == "v1_companies":
            ids = [int(x) for x in q["id"][4:-1].split(",")]
            return json.dumps([COMPANIES[i] for i in ids if i in COMPANIES]).encode(), {}
        raise AssertionError(url)

    def n(self, table):
        return sum(1 for t, _ in self.calls if t == table)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(WikiRateAnswers, "min_interval", 0.0)
    monkeypatch.setattr(wr, "DEFAULT_METRICS", {101: "assurance", 202: "climate_disclosure"})
    monkeypatch.setattr(wr, "PAGE", 2)
    monkeypatch.setenv("WIKIRATE_API_KEY", TOKEN)
    monkeypatch.setenv("WIKIRATE_PUBLISHABLE_KEY", PUB)


def run(home, srv, monkeypatch, **kw):
    monkeypatch.setattr(wh_http, "get_with_headers", srv)
    return ingest(home, ["wikirate_answers"], **kw)["wikirate_answers"]


# ----------------------------------------------------------------------------- pure functions
def test_parse_identifiers_and_flatten():
    ids = parse_identifiers(COMPANIES[1]["company_identifiers"])
    assert ids["lei"] == "213800LH1BZ3DI6G760" and ids["isin"] == "DE0008618737|GB0007980591" and ids["cik"] == "0000313807"
    assert ids["wikidata"] == "Q152057" and json.loads(ids["other_identifiers"]) == {"ticker": "BP"}
    empty = parse_identifiers(None)
    assert all(v is None for v in empty.values())
    row = flatten_answer(answer(5, 1, 101), "assurance", "2026-12-15")
    assert row["metric_name"] == "Level of assurance" and row["license_abbreviation"] == "CC BY 4.0" and row["source_names"] == "Annual Report 2024"
    assert row["answer_id"] == 5 and row["year"] == 2024 and row["fetched"] == "2026-12-15" and row["role"] == "assurance"


def test_license_confidence_rules():
    from causaterra.warehouse.wikirate import licence_confidence as lc

    assert lc("Global Reporting Initiative", "Annual Report 2019") == "sourced"
    assert lc("Commons", None) == "label_trusted" and lc("GreenDex", "") == "label_trusted"  # decision 2026-12-16
    assert lc("Some New Designer", None) == "unverified"
    assert lc("Commons", "x", {"commons": "unverified"}) == "unverified"  # a designers-file entry reverses the decision
    nzt = "Net Zero Tracker"
    assert lc(nzt, "Net Zero Tracker Dataset 12/2024 snapshot") == "upstream_restricted"  # December 2024: may be CC BY-NC
    assert lc(nzt, "Net Zero Tracker Dataset 01/2024 snapshot") == "sourced" and lc(nzt, "Net Zero Tracker Dataset 12/2022 snapshot") == "sourced"
    assert lc(nzt, "Net Zero Tracker Dataset 01/2024 snapshot; Net Zero Tracker Dataset 12/2024 snapshot") == "upstream_restricted"
    assert lc(nzt, "Prudential Net Zero Goals Related Document 2021") == "upstream_restricted"  # not a dated snapshot
    assert lc(nzt, None) == "upstream_restricted"
    assert lc("  CDP ", "CDP 2020") == "upstream_restricted"
    assert lc("Commons", "x", {"commons": "upstream_restricted"}) == "upstream_restricted"  # file rule extends the defaults
    assert lc("Net Zero Tracker", "x", {"net zero tracker": "sourced"}) == "sourced"  # and can reclassify them
    assert flatten_answer(answer(5, 1, 101), "assurance", "2026-12-15")["license_confidence"] == "sourced"


def test_designer_rules_file_flows_into_the_table_and_rejects_bad_values(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    (home.reference / "wikirate_designers.csv").write_text("designer,confidence\nWikirate International e.V.,upstream_restricted\n", encoding="utf-8")
    assert run(home, Server(), monkeypatch) == "ok"
    assert set(pd.read_parquet(home.processed / "wikirate_answers.parquet")["license_confidence"]) == {"upstream_restricted"}
    (home.reference / "wikirate_designers.csv").write_text("designer,confidence\nX,maybe\n", encoding="utf-8")
    assert ingest(home, ["wikirate_answers"], fetch=False)["wikirate_answers"].startswith("unavailable")


# ----------------------------------------------------------------------------- source
def test_registered_open_bulk_with_both_credentials():
    from causaterra.warehouse import get_source

    s = get_source("wikirate_answers")
    assert s.tier == "bulk" and s.meta.redistribution == "open" and set(s.credentials) == {"WIKIRATE_API_KEY", "WIKIRATE_PUBLISHABLE_KEY"}


def test_missing_publishable_key_is_unavailable_and_requests_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("WIKIRATE_PUBLISHABLE_KEY")
    srv = Server()
    status = run(DataHome(tmp_path), srv, monkeypatch)
    assert status.startswith("unavailable") and "WIKIRATE_PUBLISHABLE_KEY" in status and srv.calls == []


def test_full_run_tables_headers_and_no_key_on_disk(tmp_path, monkeypatch):
    home, srv = DataHome(tmp_path), Server()
    assert run(home, srv, monkeypatch) == "ok"
    h = srv.headers[0]
    assert h["apikey"] == PUB and h["x-api-token"] == TOKEN and h["Accept-Profile"] == "api"
    a = pd.read_parquet(home.processed / "wikirate_answers.parquet")
    assert len(a) == 8 and set(a["role"]) == {"assurance", "climate_disclosure"} and set(a["license_abbreviation"]) == {"CC BY 4.0"}
    assert (a["fetched"] != "").all() and set(a["metric_name"]) == {"Level of assurance"}
    c = pd.read_parquet(home.processed / "wikirate_companies.parquet").set_index("company_id")
    assert c.loc[1, "lei"] == "213800LH1BZ3DI6G760" and c.loc[1, "cik"] == "0000313807" and c.loc[1, "hq_country_iso2"] == "GB"
    assert pd.isna(c.loc[2, "lei"]) and pd.isna(c.loc[3, "isin"]) and c.loc[1, "n_answers"] == 4
    m = pd.read_parquet(home.processed / "wikirate_metrics.parquet").set_index("metric_id")
    assert m.loc[101, "n_answers"] == 5 and m.loc[202, "role"] == "climate_disclosure" and m.loc[101, "name"] == "Metric 101"
    assert srv.n("v1_answers") == 2 + 3 + 2  # two probes, then ceil(5/2) + ceil(3/2) pages
    blob = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in home.root.rglob("*") if p.suffix in {".json", ".csv"})
    assert TOKEN not in blob and PUB not in blob


def test_unchanged_run_costs_only_probes(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    again = Server()
    assert run(home, again, monkeypatch) == "ok"
    assert [t for t, _ in again.calls] == ["v1_metrics", "v1_answers", "v1_answers"]  # no pages, no companies


def test_changed_metric_alone_is_downloaded_again(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    srv = Server()
    srv.data[101][1] = answer(2, 2, 101, value="Reasonable assurance", updated="2026-12-01T00:00:00+00:00")  # an edit, same count
    assert run(home, srv, monkeypatch) == "ok"
    pages = [q for t, q in srv.calls if t == "v1_answers" and q["select"] != "updated_at"]
    assert {q["metric_id"] for q in pages} == {"eq.101"} and len(pages) == 3
    a = pd.read_parquet(home.processed / "wikirate_answers.parquet").set_index("answer_id")
    assert a.loc[2, "value"] == "Reasonable assurance"


def test_new_answer_is_picked_up_by_count_change(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    srv = Server()
    srv.data[202].append(answer(13, 3, 202, value="Yes", year=2021, updated="2020-01-01T00:00:00+00:00"))  # older timestamp, higher count
    assert run(home, srv, monkeypatch) == "ok"
    assert len(pd.read_parquet(home.processed / "wikirate_answers.parquet")) == 9
    assert [q["metric_id"] for t, q in srv.calls if t == "v1_answers" and q["select"] != "updated_at"] == ["eq.202"] * 2
    assert 3 in set(pd.read_parquet(home.processed / "wikirate_companies.parquet")["company_id"])


@pytest.mark.parametrize("code", [429, 503])
def test_rate_limit_stops_with_progress_saved_and_next_run_resumes(tmp_path, monkeypatch, code):
    home = DataHome(tmp_path)
    first = Server()
    first.fail_at, first.fail_code = 6, code  # metrics, probe 101, page 0, page 2, (probe 202 ok at 5) then call 6 refused
    status = run(home, first, monkeypatch)
    assert status.startswith("unavailable") and str(code) in status and "re-run" in status and TOKEN not in status and PUB not in status
    raw = home.raw("wikirate_answers")
    saved = sorted(p.name for p in (raw / "answers").glob("*.gz"))
    assert saved == ["101_00000000.json.gz", "101_00000002.json.gz", "101_00000004.json.gz"][: len(saved)] and len(saved) >= 2
    st = json.loads((raw / "state.json").read_text())["metrics"]
    assert st["101"]["complete"] is True and "202" not in st or st["202"]["complete"] is False

    second = Server()
    assert run(home, second, monkeypatch) == "ok"
    pages = [(q["metric_id"], q["offset"]) for t, q in second.calls if t == "v1_answers" and q["select"] != "updated_at"]
    assert all(m == "eq.202" for m, _ in pages) and ("eq.101", "0") not in pages  # metric 101 is not downloaded again
    assert len(pd.read_parquet(home.processed / "wikirate_answers.parquet")) == 8


def test_stop_in_the_middle_of_a_metric_resumes_at_the_next_page(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    first = Server()
    first.fail_at = 5  # metrics, probe 101, page 0, page 2, then refused at page 4
    assert run(home, first, monkeypatch).startswith("unavailable")
    st = json.loads((home.raw("wikirate_answers") / "state.json").read_text())["metrics"]["101"]
    assert st["complete"] is False and st["next_offset"] == 4
    second = Server()
    assert run(home, second, monkeypatch) == "ok"
    first_pages = [q["offset"] for t, q in second.calls if t == "v1_answers" and q["metric_id"] == "eq.101" and q["select"] != "updated_at"]
    assert first_pages == ["4"]  # only the missing page


def test_cloudflare_style_html_is_reported_not_crashed(tmp_path, monkeypatch):
    srv = Server()
    srv.html = True
    status = run(DataHome(tmp_path), srv, monkeypatch)
    assert status.startswith("unavailable") and "non-JSON" in status


def test_user_metric_file_adds_ids(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    (home.reference / "wikirate_metrics.csv").write_text("metric_id,role\n303,mine\n", encoding="utf-8")
    srv = Server()
    srv.data[303] = [answer(30, 2, 303)]
    assert run(home, srv, monkeypatch) == "ok"
    a = pd.read_parquet(home.processed / "wikirate_answers.parquet")
    assert set(a.loc[a.metric_id == 303, "role"]) == {"mine"} and len(a) == 9


def test_offline_build(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    (home.processed / "wikirate_answers.parquet").unlink()
    assert ingest(home, ["wikirate_answers"], fetch=False) == {"wikirate_answers": "ok"} and (home.processed / "wikirate_answers.parquet").exists()
