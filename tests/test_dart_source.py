"""
Step 5b: `kr_dart_financials`. Network mocked. The shapes follow the Open DART developer guide read on 2026-12-16
(`corpCode.xml` ZIP with `<list>` rows; `fnlttMultiAcnt.json` -> `{"status", "message", "list": [...]}`; status codes 000/013/020/...).
Not yet run live: it needs the user's own DART key.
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
from causaterra.warehouse import dart
from causaterra.warehouse import http as wh_http
from causaterra.warehouse.dart import KRDartFinancials, facts_from_answer, firm_years, parse_amount, parse_corp_zip

KEY = "k" * 40


def corp_zip(rows=None) -> bytes:
    rows = rows or [("00126380", "삼성전자", "SAMSUNG ELECTRONICS", "005930"), ("00164779", "SK하이닉스", "SK hynix", "000660"), ("00999999", "Private Co", "", " ")]
    xml = "<result>" + "".join(f"<list><corp_code>{c}</corp_code><corp_name>{n}</corp_name><corp_eng_name>{e}</corp_eng_name><stock_code>{s}</stock_code><modify_date>20240101</modify_date></list>" for c, n, e, s in rows) + "</result>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("CORPCODE.xml", xml.encode("utf-8"))
    return buf.getvalue()


def acct(corp, year, name, cur, prev=None, prev2=None, *, fs="CFS", sj="BS", stock="005930", rcept="20250311000001"):
    r = {"rcept_no": rcept, "reprt_code": "11011", "bsns_year": str(year), "corp_code": corp, "stock_code": stock, "fs_div": fs, "fs_nm": "x", "sj_div": sj, "sj_nm": "x",
         "account_nm": name, "thstrm_nm": f"제 {year} 기", "thstrm_dt": f"{year}.12.31 현재", "thstrm_amount": cur, "frmtrm_nm": "전기", "frmtrm_dt": f"{year - 1}.12.31 현재",
         "frmtrm_amount": prev, "ord": "1", "currency": "KRW"}
    if prev2 is not None:
        r.update({"bfefrmtrm_nm": "전전기", "bfefrmtrm_dt": f"{year - 2}.12.31 현재", "bfefrmtrm_amount": prev2})
    return r


class FakeDart:
    def __init__(self, answers=None, corp=None, fail=None):
        self.answers, self.corp, self.fail, self.calls = answers or {}, corp or corp_zip(), fail, []

    def __call__(self, url, *, timeout=60):
        p = urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(p.query))
        self.calls.append((p.path.rsplit("/", 1)[1], q))
        assert q["crtfc_key"] == KEY
        if self.fail:
            raise self.fail
        if p.path.endswith("corpCode.xml"):
            return self.corp
        year = int(q["bsns_year"])
        rows = self.answers.get(year)
        if rows is None:
            return json.dumps({"status": "013", "message": "조회된 데이타가 없습니다."}).encode()
        if isinstance(rows, str):
            return json.dumps({"status": rows, "message": "x"}).encode()
        return json.dumps({"status": "000", "message": "정상", "list": rows}).encode()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr("causaterra.warehouse.spine._RateLimited._throttle", lambda self: None)
    monkeypatch.setattr(KRDartFinancials, "first_year", 2023)
    monkeypatch.setattr(KRDartFinancials, "last_year", lambda self: 2024)
    (tmp_path / ".env").write_text(f"DART_API_KEY={KEY}\n", encoding="utf-8")
    return DataHome(tmp_path)


def test_parse_amount_and_corp_zip():
    assert parse_amount("9,999,999,999") == 9_999_999_999.0 and parse_amount("-") is None and parse_amount("") is None and parse_amount(None) is None
    assert parse_amount("-1,500") == -1500.0 and parse_amount("(2,000)") == -2000.0 and parse_amount("n/a") is None
    c = parse_corp_zip(corp_zip()).set_index("corp_code")
    assert c.loc["00126380", "stock_code"] == "005930" and bool(c.loc["00126380", "listed"]) and not bool(c.loc["00999999", "listed"])
    with pytest.raises(ValueError):
        parse_corp_zip(b'{"status":"010"}')


def test_facts_cover_three_terms_and_firm_years_prefer_consolidated_and_show_restatements():
    a24 = [acct("00126380", 2024, "자산총계", "300", "250", "200"), acct("00126380", 2024, "당기순이익", "30", "20", "10", sj="IS"),
           acct("00126380", 2024, "자산총계", "999", "999", "999", fs="OFS"), acct("00126380", 2024, "기타", "1", "2", "3")]
    a23 = [acct("00126380", 2023, "자산총계", "250", "200", "150", rcept="20240312000001"), acct("00126380", 2023, "당기순이익", "20", "10", "5", sj="IS", rcept="20240312000001")]
    facts = pd.DataFrame(facts_from_answer({"list": a23}) + facts_from_answer({"list": a24}))
    assert set(facts.term) == {"current", "previous", "before_previous"} and facts[facts.account_nm == "기타"].shape[0] == 3
    fy = firm_years(facts).set_index("fiscal_year")
    assert set(fy.basis) == {"CFS"}  # the separate (OFS) figures are not used when consolidated ones exist
    assert fy.loc[2024, "assets_first"] == 300.0 and fy.loc[2024, "net_income_latest"] == 30.0
    assert fy.loc[2023, "assets_first"] == 250.0 and fy.loc[2023, "assets_latest"] == 250.0  # 2024 report says 250 for 2023 too
    assert fy.loc[2022, "assets_first"] == 200.0  # only the 2023 report (previous) and 2024 report (before previous): first = earliest report


def test_restated_prior_year_shows_first_and_latest_values():
    a23 = [acct("00126380", 2023, "자산총계", "250", "200", None, rcept="R23")]
    a24 = [acct("00126380", 2024, "자산총계", "300", "260", "200", rcept="R24")]  # 2023 restated from 250 to 260
    fy = firm_years(pd.DataFrame(facts_from_answer({"list": a23}) + facts_from_answer({"list": a24}))).set_index("fiscal_year")
    assert fy.loc[2023, "assets_first"] == 250.0 and fy.loc[2023, "assets_latest"] == 260.0
    assert (fy.loc[2023, "rcept_no_first"], fy.loc[2023, "rcept_no_latest"]) == ("R23", "R24")


def test_separate_statements_used_only_when_no_consolidated(home):
    f = pd.DataFrame(facts_from_answer({"list": [acct("00164779", 2024, "자산총계", "70", "60", fs="OFS", stock="000660")]}))
    out = firm_years(f)
    assert set(out.basis) == {"OFS"} and out.set_index("fiscal_year").loc[2024, "assets_first"] == 70.0


def test_fetch_build_batches_resume_and_status_013(home, monkeypatch):
    api = FakeDart({2024: [acct("00126380", 2024, "자산총계", "300", "250"), acct("00164779", 2024, "자산총계", "70", "60", stock="000660")]})
    monkeypatch.setattr(wh_http, "get_bytes", api)
    assert ingest(home, ["kr_dart_financials"])["kr_dart_financials"] == "ok"
    asked = [(e, q.get("bsns_year"), q.get("corp_code")) for e, q in api.calls]
    assert asked[0][0] == "corpCode.xml" and ("fnlttMultiAcnt.json", "2023", "00126380,00164779") in asked and ("fnlttMultiAcnt.json", "2024", "00126380,00164779") in asked  # listed only
    corps = pd.read_parquet(home.processed / "kr_dart_corporations.parquet")
    assert len(corps) == 3 and corps.listed.sum() == 2
    fy = pd.read_parquet(home.processed / "kr_dart_firm_years.parquet")
    assert sorted(fy.corp_code.unique()) == ["00126380", "00164779"] and fy[fy.corp_code == "00126380"].fiscal_year.max() == 2024
    n = len(api.calls)
    assert ingest(home, ["kr_dart_financials"])["kr_dart_financials"] == "ok"
    assert len(api.calls) == n  # every part is on disk: nothing asked again


def test_batches_of_one_hundred(home, monkeypatch):
    rows = [(f"{i:08d}", f"C{i}", "", f"{i:06d}") for i in range(1, 251)]
    api = FakeDart(corp=corp_zip(rows))
    monkeypatch.setattr(KRDartFinancials, "first_year", 2024)
    monkeypatch.setattr(wh_http, "get_bytes", api)
    ingest(home, ["kr_dart_financials"])
    sizes = [len(q["corp_code"].split(",")) for e, q in api.calls if e == "fnlttMultiAcnt.json"]
    assert sizes == [100, 100, 50]


@pytest.mark.parametrize("status,text", [("020", "request limit"), ("010", "not registered"), ("800", "maintenance")])
def test_api_status_stops_and_keeps_saved_parts(home, monkeypatch, status, text):
    api = FakeDart({2023: [acct("00126380", 2023, "자산총계", "250", "200")], 2024: status})
    monkeypatch.setattr(wh_http, "get_bytes", api)
    result = ingest(home, ["kr_dart_financials"])["kr_dart_financials"]
    assert result.startswith("unavailable") and status in result and text in result and KEY not in result
    saved = sorted(p.name for p in home.raw("kr_dart_financials").glob("*.json.gz"))
    assert len(saved) == 1 and saved[0].startswith("2023_")  # the finished year is kept; the failed one is not written


def test_http_error_and_missing_key_name_no_url_or_key(home, monkeypatch, tmp_path):
    monkeypatch.setattr(wh_http, "get_bytes", FakeDart(fail=urllib.error.HTTPError("https://x", 503, "err", {}, None)))
    msg = ingest(home, ["kr_dart_financials"])["kr_dart_financials"]
    assert "503" in msg and KEY not in msg and "opendart.fss.or.kr/api" not in msg
    no_key = ingest(DataHome(tmp_path / "other"), ["kr_dart_financials"])["kr_dart_financials"]
    assert no_key.startswith("unavailable") and "DART_API_KEY" in no_key


def test_universe_filters_by_stock_code_ticker_or_corp_code(home, monkeypatch):
    api = FakeDart()
    monkeypatch.setattr(KRDartFinancials, "first_year", 2024)
    monkeypatch.setattr(wh_http, "get_bytes", api)
    ingest(home, ["kr_dart_financials"], universe=pd.DataFrame({"ticker": ["005930.KS", "AAPL"]}))
    assert [q["corp_code"] for e, q in api.calls if e == "fnlttMultiAcnt.json"] == ["00126380"]
    n = len(api.calls)
    nomatch = ingest(home, ["kr_dart_financials"], universe=pd.DataFrame({"ticker": ["AAPL"]}), refresh=False)["kr_dart_financials"]
    assert nomatch.startswith("unavailable") and "no listed company matches" in nomatch
    assert [e for e, q in api.calls[n:]] == []  # nothing new was requested


def test_first_and_latest_follow_filing_date_not_report_year():
    """Seen live (Hyundai Motor): the 2021 report was re-filed on 2024-03-14, a day after the 2023 report (2024-03-13)."""
    a22 = [acct("00164742", 2022, "매출액", "117", "110", rcept="20230315000001", sj="IS")]     # 2021 revenue as first reported: 110
    a23 = [acct("00164742", 2023, "매출액", "160", "142", "112", rcept="20240313001451", sj="IS")]  # 2021 shown as 112
    a21_amended = [acct("00164742", 2021, "매출액", "116", "100", rcept="20240314001466", sj="IS")]  # the amended 2021 report: 116
    facts = pd.DataFrame(sum((facts_from_answer({"list": a}) for a in (a22, a23, a21_amended)), []))
    row = firm_years(facts).set_index("fiscal_year").loc[2021]
    assert (row.revenue_first, row.revenue_latest) == (110.0, 116.0)
    assert (row.rcept_no_first, row.rcept_no_latest) == ("20230315000001", "20240314001466")
