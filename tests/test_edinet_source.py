"""
Step 5b: `jp_edinet_summary`. Network mocked; response shapes follow the live EDINET list/document API as served
by the Felo wrapper (checked 2026-12-15). The document is synthetic but uses the real element and context names.
"""

from __future__ import annotations

import gzip
import io
import json
import urllib.error
import urllib.parse
import zipfile

import pandas as pd
import pytest

from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse import http as wh_http
from causaterra.warehouse.edinet import (
    JPEDINETSummary,
    facts_from_zip,
    match_edinet,
    parse_day,
    parse_summary,
    sec_code_from_ticker,
    trim_zip,
)

KEY = "felo-secret-key-xyz"

HEADER = """<html xmlns:xbrli="http://www.xbrl.org/2003/instance"><xbrli:context id="CurrentYearDuration"><xbrli:entity/><xbrli:period>
<xbrli:startDate>2022-04-01</xbrli:startDate><xbrli:endDate>2023-03-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="Prior1YearDuration"><xbrli:period><xbrli:startDate>2021-04-01</xbrli:startDate><xbrli:endDate>2022-03-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="CurrentYearInstant"><xbrli:period><xbrli:instant>2023-03-31</xbrli:instant></xbrli:period></xbrli:context>
<xbrli:context id="Prior1YearInstant"><xbrli:period><xbrli:instant>2022-03-31</xbrli:instant></xbrli:period></xbrli:context>
<xbrli:context id="CurrentYearInstant_NonConsolidatedMember"><xbrli:period><xbrli:instant>2023-03-31</xbrli:instant></xbrli:period></xbrli:context>
</html>"""


def fact(name, ctx, val, unit="JPY", scale="6", extra=""):
    return f'<ix:nonFraction name="jpcrp_cor:{name}" contextRef="{ctx}" unitRef="{unit}" scale="{scale}" format="ixt:numdotdecimal"{extra}>{val}</ix:nonFraction>'


def summary(total_assets=("1,185,393", "1,211,569"), revenue=("23,080", "22,099"), ni=("1,601", "1,606")):
    return "<html><body>" + "".join([
        fact("TotalAssetsSummaryOfBusinessResults", "CurrentYearInstant", total_assets[0]),
        fact("TotalAssetsSummaryOfBusinessResults", "Prior1YearInstant", total_assets[1]),
        fact("TotalAssetsSummaryOfBusinessResults", "CurrentYearInstant_NonConsolidatedMember", "999"),  # dimensional: ignored
        fact("NetSalesSummaryOfBusinessResults", "CurrentYearDuration", revenue[0]),
        fact("NetSalesSummaryOfBusinessResults", "Prior1YearDuration", revenue[1]),
        fact("OperatingRevenue1SummaryOfBusinessResults", "CurrentYearDuration", "55"),  # lower priority than NetSales
        fact("ProfitLossAttributableToOwnersOfParentSummaryOfBusinessResults", "CurrentYearDuration", ni[0]),
        fact("ProfitLossAttributableToOwnersOfParentSummaryOfBusinessResults", "Prior1YearDuration", "1,606", extra=' sign="-"'),
        fact("BasicEarningsLossPerShareSummaryOfBusinessResults", "CurrentYearDuration", "139.29", unit="JPYPerShares", scale="0"),
        '<ix:nonFraction name="jpcrp_cor:NetSalesSummaryOfBusinessResults" contextRef="Prior1YearInstant" unitRef="JPY" xsi:nil="true"/>',
    ]) + "</body></html>"


def yuho_zip(**kw):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("XBRL/PublicDoc/0000000_header_x_ixbrl.htm", HEADER)
        z.writestr("XBRL/PublicDoc/0101010_honbun_x_ixbrl.htm", summary(**kw))
        z.writestr("XBRL/PublicDoc/0102010_honbun_x_ixbrl.htm", "<html>big other section</html>")
        z.writestr("XBRL/PublicDoc/images/a.png", b"png")
    return buf.getvalue()


# ----------------------------------------------------------------------------- pure functions
def test_parse_summary_priority_dimensions_units_signs_and_nil():
    rows = {(r["concept"], r["period_end"]): r for r in parse_summary(summary(), HEADER)}
    assert rows[("total_assets", "2023-03-31")]["value"] == 1_185_393e6
    assert rows[("total_assets", "2022-03-31")]["value"] == 1_211_569e6
    assert ("total_assets", "2023-03-31") in rows and rows[("total_assets", "2023-03-31")]["basis"] == "jgaap"
    assert rows[("total_revenue", "2023-03-31")]["value"] == 23_080e6  # NetSales beats OperatingRevenue1
    assert rows[("total_revenue", "2023-03-31")]["source_element"] == "NetSalesSummaryOfBusinessResults"
    assert rows[("net_income", "2022-03-31")]["value"] == -1_606e6  # sign="-"
    assert rows[("total_revenue", "2022-03-31")]["period_start"] == "2021-04-01"
    assert len(rows) == 6  # no per-share fact, no dimensional context, no nil fact


def test_parse_summary_conflicting_duplicates_are_dropped():
    html = summary() + fact("NetSalesSummaryOfBusinessResults", "CurrentYearDuration", "99,999")
    rows = {(r["concept"], r["period_end"]): r for r in parse_summary(html, HEADER)}
    assert ("total_revenue", "2023-03-31") not in rows  # two different values for one element and period: never choose
    assert ("total_revenue", "2022-03-31") in rows


def test_trim_zip_keeps_only_verbatim_summary_and_header():
    trimmed, status = trim_zip(yuho_zip())
    assert status == "ok"
    names = zipfile.ZipFile(io.BytesIO(trimmed)).namelist()
    assert len(names) == 2 and any("0101010" in n for n in names) and any("0000000" in n for n in names)
    assert zipfile.ZipFile(io.BytesIO(trimmed)).read(names[0] if "0000000" in names[0] else names[1]).decode() == HEADER
    assert trim_zip(b"<html>error</html>") == (None, "not_zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("XBRL/PublicDoc/0102010_honbun_x.htm", "x")
    assert trim_zip(buf.getvalue()) == (None, "no_summary")
    assert len(facts_from_zip(trimmed)) == 6


def test_parse_day_and_ticker_codes():
    day = {"results": [
        {"docID": "S1", "docTypeCode": "120", "secCode": "72030", "edinetCode": "E1", "filerName": "A", "periodEnd": "2023-03-31", "submitDateTime": "2023-06-28 09:00", "xbrlFlag": "1"},
        {"docID": "S2", "docTypeCode": "140", "secCode": "72030", "edinetCode": "E1"},  # quarterly: not kept
        {"docID": "S3", "docTypeCode": "120", "secCode": None, "edinetCode": "E2"},  # unlisted filer: not kept
        {"docID": "S4", "docTypeCode": "130", "secCode": "285A0", "edinetCode": "E3", "xbrlFlag": "0"},
    ]}
    rows = parse_day(day)
    assert [r["doc_id"] for r in rows] == ["S1", "S4"] and rows[0]["xbrl"] and not rows[1]["xbrl"] and rows[1]["doc_type"] == "yuho_amended"
    assert (sec_code_from_ticker("7203.T"), sec_code_from_ticker("285A"), sec_code_from_ticker("AAPLX"), sec_code_from_ticker(None)) == ("72030", "285A0", None, None)


def test_match_order_and_ambiguity():
    f = pd.DataFrame({"edinet_code": ["E1", "E2", "E3"], "sec_code": ["72030", "99840", "99840"]})
    uni = pd.DataFrame({"firm_id": ["a", "b", "c", "d", "e"],
                        "edinet_code": ["E1", None, None, None, None], "sec_code": [None, "7203", None, None, None],
                        "ticker": [None, None, "7203.T", "9984.T", "ZZZZ.T"]})
    cw = match_edinet(uni, f).set_index("firm_id")
    assert cw.loc["a", "match"] == "edinet_code" and cw.loc["a", "sec_code"] == "72030"
    assert cw.loc["b", "match"] == "sec_code" and cw.loc["b", "edinet_code"] == "E1"
    assert cw.loc["c", "match"] == "ticker" and cw.loc["c", "edinet_code"] == "E1"
    assert cw.loc["d", "match"] == "ambiguous" and pd.isna(cw.loc["d", "edinet_code"])
    assert cw.loc["e", "match"] == "unmatched"


# ----------------------------------------------------------------------------- source
DAYS = ["2023-06-26", "2023-06-27", "2023-06-28", "2023-06-29", "2023-06-30"]


def listing(ds):
    res = [{"docID": f"X{ds[-2:]}", "docTypeCode": "030", "secCode": None, "edinetCode": "E9"}]  # noise on every day
    if ds == "2023-06-28":
        res.append({"docID": "S100AAAA", "docTypeCode": "120", "secCode": "72030", "edinetCode": "E02144", "filerName": "Toyota",
                    "periodStart": "2022-04-01", "periodEnd": "2023-03-31", "submitDateTime": "2023-06-28 09:00", "xbrlFlag": "1"})
        res.append({"docID": "S100BBBB", "docTypeCode": "120", "secCode": "13010", "edinetCode": "E00001", "filerName": "Other",
                    "periodStart": "2022-04-01", "periodEnd": "2023-03-31", "submitDateTime": "2023-06-28 09:00", "xbrlFlag": "1"})
    return json.dumps({"metadata": {"status": "200", "resultset": {"count": len(res)}}, "results": res}).encode()


UNIVERSE = pd.DataFrame({"firm_id": ["JP_TOYOTA", "JP_NONE"], "ticker": ["7203.T", "9999.T"]})


class Server:
    def __init__(self, fail_on=None, fail_code=429):
        self.calls: list[str] = []
        self.headers: list[dict] = []
        self.fail_on, self.fail_code = fail_on, fail_code

    def __call__(self, url, *, timeout=60, headers=None):
        self.calls.append(url)
        self.headers.append(dict(headers or {}))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if self.fail_on is not None and len(self.calls) >= self.fail_on:
            raise urllib.error.HTTPError(url, self.fail_code, "x", {}, None)
        if "/documents.json" in url:
            return listing(q["date"][0])
        if "/documents/S100AAAA" in url:
            return yuho_zip()
        raise urllib.error.HTTPError(url, 404, "nf", {}, None)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(JPEDINETSummary, "min_interval", 0.0)
    monkeypatch.setattr(JPEDINETSummary, "start_date", DAYS[0])
    monkeypatch.setattr(JPEDINETSummary, "end_date", DAYS[-1])
    monkeypatch.setattr(JPEDINETSummary, "save_every", 2)
    monkeypatch.setenv("FELO_API_KEY", KEY)
    monkeypatch.delenv("EDINET_API_KEY", raising=False)


def run(home, srv, monkeypatch, **kw):
    monkeypatch.setattr(wh_http, "get_bytes", srv)
    return ingest(home, ["jp_edinet_summary"], universe=UNIVERSE, **kw)["jp_edinet_summary"]


def test_no_key_is_unavailable_and_requests_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("FELO_API_KEY", raising=False)
    srv = Server()
    status = run(DataHome(tmp_path), srv, monkeypatch)
    assert status.startswith("unavailable") and "FELO_API_KEY" in status and "EDINET_API_KEY" in status and srv.calls == []


def test_felo_preferred_official_key_as_fallback(tmp_path, monkeypatch):
    srv = Server()
    run(DataHome(tmp_path / "a"), srv, monkeypatch)
    assert srv.calls[0].startswith("https://openapi.felo.ai/v1/beta/edinet/") and srv.headers[0]["Authorization"] == f"Bearer {KEY}"
    monkeypatch.delenv("FELO_API_KEY")
    monkeypatch.setenv("EDINET_API_KEY", "official-key-1")
    srv2 = Server()
    run(DataHome(tmp_path / "b"), srv2, monkeypatch)
    assert srv2.calls[0].startswith("https://api.edinet-fsa.go.jp/api/v2/")
    assert srv2.headers[0]["Ocp-Apim-Subscription-Key"] == "official-key-1"


def test_full_run_archive_documents_facts_and_no_key_on_disk(tmp_path, monkeypatch):
    home, srv = DataHome(tmp_path), Server()
    assert run(home, srv, monkeypatch) == "ok"
    assert len([c for c in srv.calls if "documents.json" in c]) == 5 and len([c for c in srv.calls if "/documents/S" in c]) == 1
    raw = home.raw("jp_edinet_summary")
    assert sorted(p.name for p in (raw / "days").glob("*.gz")) == [f"{d}.json.gz" for d in DAYS]
    assert json.loads(gzip.decompress((raw / "days/2023-06-28.json.gz").read_bytes()))["metadata"]["status"] == "200"  # exact response
    assert [p.name for p in (raw / "docs").glob("*.zip")] == ["S100AAAA.zip"]  # only the matched firm's filing
    idx = pd.read_parquet(home.processed / "jp_edinet_filings.parquet")
    assert set(idx["doc_id"]) == {"S100AAAA", "S100BBBB"}  # the index covers every listed filer, not just the universe
    cw = pd.read_parquet(home.processed / "jp_edinet_crosswalk.parquet").set_index("firm_id")
    assert cw.loc["JP_TOYOTA", "match"] == "ticker" and cw.loc["JP_TOYOTA", "filings_with_summary"] == 1 and cw.loc["JP_NONE", "match"] == "unmatched"
    f = pd.read_parquet(home.processed / "jp_edinet_facts.parquet")
    assert set(f["firm_id"]) == {"JP_TOYOTA"} and set(f["currency"]) == {"JPY"} and len(f) == 6
    ta = f[(f.concept == "total_assets") & (f.period_end == "2023-03-31")].iloc[0]
    assert ta.value_latest == 1_185_393e6 and ta.fiscal_year == 2022 and ta.filed_latest == "2023-06-28" and ta.n_filings == 1
    assert json.loads((raw / "state.json").read_text())["docs"]["S100AAAA"]["status"] == "ok"
    assert not any(KEY in p.read_text(encoding="utf-8", errors="ignore") for p in home.root.rglob("*") if p.suffix in {".json", ".csv"})


@pytest.mark.parametrize("code", [429, 503, 402])
def test_rate_limit_stops_the_run_with_progress_saved_and_next_run_resumes(tmp_path, monkeypatch, code):
    home = DataHome(tmp_path)
    first = Server(fail_on=4, fail_code=code)  # days 1-3 succeed, the 4th request is refused
    status = run(home, first, monkeypatch)
    assert status.startswith("unavailable") and str(code) in status and ("quota" in status or code != 402) and "3 new days saved" in status and "re-run" in status and KEY not in status
    assert len(first.calls) == 4  # stopped at once: no retry, no sleeping
    raw = home.raw("jp_edinet_summary")
    assert sorted(p.name for p in (raw / "days").glob("*.gz")) == [f"{d}.json.gz" for d in DAYS[:3]]
    st = json.loads((raw / "state.json").read_text())
    assert sorted(st["days"]) == DAYS[:3] and {f["doc_id"] for f in st["filings"]} == {"S100AAAA", "S100BBBB"}  # saved before the stop

    second = Server()
    assert run(home, second, monkeypatch) == "ok"
    asked = [urllib.parse.parse_qs(urllib.parse.urlsplit(c).query).get("date", ["doc"])[0] for c in second.calls]
    assert asked == DAYS[3:] + ["doc"]  # only the missing days, then the one document; nothing repeated
    assert len(pd.read_parquet(home.processed / "jp_edinet_facts.parquet")) == 6


def test_rate_limit_during_documents_keeps_days_and_resumes_with_the_document(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    status = run(home, Server(fail_on=6), monkeypatch)  # 5 day lists, then the document request is refused
    assert "5 new days and 0 new documents saved" in status
    raw = home.raw("jp_edinet_summary")
    assert len(list((raw / "days").glob("*.gz"))) == 5 and not list((raw / "docs").glob("*.zip"))
    second = Server()
    assert run(home, second, monkeypatch) == "ok" and len(second.calls) == 1 and "/documents/S100AAAA" in second.calls[0]


def test_second_run_costs_no_requests_and_new_universe_reuses_archive(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    again = Server()
    assert run(home, again, monkeypatch) == "ok" and again.calls == []
    other = Server()
    monkeypatch.setattr(wh_http, "get_bytes", other)
    uni = pd.DataFrame({"firm_id": ["JP_OTHER"], "edinet_code": ["E00001"]})
    assert ingest(home, ["jp_edinet_summary"], universe=uni) == {"jp_edinet_summary": "ok"}
    assert [c for c in other.calls if "documents.json" in c] == []  # day archive reused; only the new firm's document is asked


def test_extending_the_range_fetches_only_new_days(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    run(home, Server(), monkeypatch)
    monkeypatch.setattr(JPEDINETSummary, "end_date", "2023-07-04")  # Mon 3 and Tue 4 July are new business days
    srv = Server()
    assert run(home, srv, monkeypatch) == "ok"
    assert [urllib.parse.parse_qs(urllib.parse.urlsplit(c).query)["date"][0] for c in srv.calls] == ["2023-07-03", "2023-07-04"]


def test_garbage_response_is_not_saved_as_a_covered_day(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    bad = lambda url, *, timeout=60, headers=None: b'{"message": "slow down"}'  # noqa: E731
    status = run(home, bad, monkeypatch)
    assert status.startswith("unavailable") and "unexpected response" in status
    assert not list((home.raw("jp_edinet_summary") / "days").glob("*.gz"))


def test_offline_build_and_missing_document_is_remembered(tmp_path, monkeypatch):
    home = DataHome(tmp_path)

    def srv404(url, *, timeout=60, headers=None):
        if "/documents/" in url:
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        return listing(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["date"][0])

    assert run(home, srv404, monkeypatch) == "ok"
    assert json.loads((home.raw("jp_edinet_summary") / "state.json").read_text())["docs"]["S100AAAA"]["status"] == "missing"
    again = Server()
    assert run(home, again, monkeypatch) == "ok" and again.calls == []  # a remembered 404 costs no request
    (home.processed / "jp_edinet_facts.parquet").unlink()
    assert ingest(home, ["jp_edinet_summary"], fetch=False) == {"jp_edinet_summary": "ok"} and (home.processed / "jp_edinet_facts.parquet").exists()


def test_amended_filing_is_kept_as_first_vs_latest(tmp_path, monkeypatch):
    home = DataHome(tmp_path)
    raw = home.raw("jp_edinet_summary")
    (raw / "docs").mkdir(parents=True)
    for doc, filed, ta in (("S1", "2023-06-28 09:00", "1,000"), ("S2", "2023-09-01 09:00", "1,050")):
        trimmed, _ = trim_zip(yuho_zip(total_assets=(ta, "900")))
        (raw / "docs" / f"{doc}.zip").write_bytes(trimmed)
    filings = [{"doc_id": d, "doc_type": t, "edinet_code": "E1", "sec_code": "72030", "filer_name": "T", "period_start": "2022-04-01",
                "period_end": "2023-03-31", "submitted": s, "xbrl": True, "day": s[:10]}
               for d, t, s in (("S1", "yuho", "2023-06-28 09:00"), ("S2", "yuho_amended", "2023-09-01 09:00"))]
    (raw / "state.json").write_text(json.dumps({"days": {}, "filings": filings, "docs": {}}), encoding="utf-8")
    (raw / "crosswalk.json").write_text(json.dumps([{"firm_id": "F", "edinet_code": "E1", "sec_code": "72030", "match": "ticker"}]), encoding="utf-8")
    JPEDINETSummary().build(home)
    f = pd.read_parquet(home.processed / "jp_edinet_facts.parquet")
    r = f[(f.concept == "total_assets") & (f.period_end == "2023-03-31")].iloc[0]
    assert (r.value_first, r.doc_first, r.value_latest, r.doc_latest, r.n_values, r.n_filings) == (1000e6, "S1", 1050e6, "S2", 2, 2)
