"""
Step 5b: `no_brreg_accounts`. Network mocked. Shapes follow live answers from data.brreg.no read on 2026-12-16
(Equinor ASA 923609016: six accounts, consolidated and company, in USD; DNB Bank 984851006: HTTP 500 with a layout message).
"""

from __future__ import annotations

import gzip
import io
import json
import urllib.error
import urllib.parse

import pandas as pd
import pytest

from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse import http as wh_http
from causaterra.warehouse.brreg import digits, match_name, parse_accounts, parse_unit


def account(org="923609016", year=2024, kind="KONSERN", rid=1, assets=100.0, equity=40.0, liabilities=60.0, income=7.0, cur="USD"):
    return {"id": rid, "journalnr": f"J{rid}", "regnskapstype": kind, "virksomhet": {"organisasjonsnummer": org, "organisasjonsform": "ASA", "morselskap": True},
            "regnskapsperiode": {"fraDato": f"{year}-01-01", "tilDato": f"{year}-12-31"}, "valuta": cur, "avviklingsregnskap": False, "oppstillingsplan": "store",
            "revisjon": {"ikkeRevidertAarsregnskap": False, "fravalgRevisjon": False}, "regnkapsprinsipper": {"smaaForetak": False, "regnskapsregler": "IFRS"},
            "egenkapitalGjeld": {"sumEgenkapitalGjeld": assets, "egenkapital": {"sumEgenkapital": equity}, "gjeldOversikt": {"sumGjeld": liabilities}},
            "eiendeler": {"sumEiendeler": assets}, "resultatregnskapResultat": {"aarsresultat": income, "driftsresultat": {"driftsinntekter": {"sumDriftsinntekter": 500.0}}}}


def unit(org="923609016", name="EQUINOR ASA"):
    return {"organisasjonsnummer": org, "navn": name, "organisasjonsform": {"kode": "ASA"}, "naeringskode1": {"kode": "06.100", "beskrivelse": "Utvinning av råolje"},
            "antallAnsatte": 21182, "erIKonsern": True, "konkurs": False, "underAvvikling": False, "sisteInnsendteAarsregnskap": 2025,
            "institusjonellSektorkode": {"kode": "1120"}, "registreringsdatoEnhetsregisteret": "1995-03-12"}


class FakeBrreg:
    def __init__(self, units, accounts, bank=(), fail=None):
        self.units, self.accounts, self.bank, self.fail, self.calls = units, accounts, set(bank), fail, []

    def __call__(self, url, *, timeout=60, headers=None, **kw):
        p = urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(p.query))
        self.calls.append((p.path, q))
        if self.fail:
            raise self.fail
        last = p.path.rsplit("/", 1)[1]
        if p.path == "/enhetsregisteret/api/enheter":
            hits = [u for u in self.units.values() if q["navn"].lower() in u["navn"].lower()]
            return json.dumps({"_embedded": {"enheter": hits}} if hits else {"page": {"totalElements": 0}}).encode()
        if p.path.startswith("/enhetsregisteret/api/enheter/"):
            if last not in self.units:
                raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO(b""))
            return json.dumps(self.units[last]).encode()
        if last in self.bank:
            raise urllib.error.HTTPError(url, 500, "err", {}, io.BytesIO('{"message":"Regnskapet inneholder en oppstillingsplan som ikke er stottet (BANK)"}'.encode()))
        if last not in self.accounts:
            raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO(b""))
        return json.dumps(self.accounts[last]).encode()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr("causaterra.warehouse.spine._RateLimited._throttle", lambda self: None)
    return DataHome(tmp_path)


def universe(rows):
    return pd.DataFrame(rows)


def test_digits_and_match_name():
    assert digits("923 609 016") == "923609016" and digits(923609016) == "923609016" and digits("12345") is None and digits(None) is None and digits(float("nan")) is None
    hits = [{"navn": "EQUINOR ASA", "organisasjonsnummer": "1"}, {"navn": "EQUINOR ENERGY AS", "organisasjonsnummer": "2"}]
    assert match_name("Equinor ASA", hits) == ("name_exact", "1")  # legal form words do not matter
    assert match_name("Equinor", hits)[0] == "name_exact"
    assert match_name("Equin", hits) == ("none", None)  # no substring match
    twice = hits + [{"navn": "Equinor ASA", "organisasjonsnummer": "3"}]
    assert match_name("Equinor", twice) == ("ambiguous", None)
    assert match_name("", hits) == ("none", None)


def test_parse_accounts_and_unit():
    rows = parse_accounts([account(kind="KONSERN"), account(kind="SELSKAP", rid=2)], firm_id="F1")
    assert [r["basis"] for r in rows] == ["consolidated", "company"] and rows[0]["fiscal_year"] == 2024 and rows[0]["audited"] is True
    assert rows[0]["assets"] == 100.0 and rows[0]["equity"] == 40.0 and rows[0]["revenue"] == 500.0 and rows[0]["net_income"] == 7.0 and rows[0]["operating_result"] is None
    u = parse_unit(unit())
    assert u["org_form"] == "ASA" and u["nace1"] == "06.100" and u["employees"] == 21182 and u["in_group"] is True and u["under_liquidation"] is False


def test_fetch_build_prefers_consolidated_and_links_by_number_and_name(home, monkeypatch):
    units = {"923609016": unit(), "984851006": unit("984851006", "DNB BANK ASA"), "111111111": unit("111111111", "SMALL AS")}
    accounts = {"923609016": [account(kind="KONSERN", rid=1), account(kind="SELSKAP", rid=2), account(year=2023, kind="SELSKAP", rid=3)], "111111111": [account("111111111", kind="SELSKAP", rid=4, cur="NOK")]}
    api = FakeBrreg(units, accounts, bank={"984851006"})
    monkeypatch.setattr(wh_http, "get_bytes", api)
    uni = universe([{"firm_id": "A", "name": "Equinor", "org_number": "923 609 016"}, {"firm_id": "B", "name": "DNB Bank"}, {"firm_id": "C", "name": "Small"},
                    {"firm_id": "D", "name": "Nobody Ltd"}])
    status = ingest(home, ["no_brreg_accounts"], universe=uni, fetch=True)
    assert status["no_brreg_accounts"] == "ok"
    searches = [q["navn"] for p, q in api.calls if p == "/enhetsregisteret/api/enheter"]
    assert searches == ["DNB Bank", "Small", "Nobody Ltd"]  # firm A had a number: no name search
    cw = pd.read_parquet(home.processed / "no_brreg_crosswalk.parquet").set_index("firm_id")
    assert cw.loc["A", "match"] == "org_number" and cw.loc["B", "match"] == "name_exact" and cw.loc["D", "match"] == "none"
    assert cw.loc["B", "accounts_status"] == "unsupported_layout" and cw.loc["A", "accounts_status"] == "ok" and cw.loc["C", "unit_name"] == "SMALL AS"
    acc = pd.read_parquet(home.processed / "no_brreg_accounts.parquet")
    assert set(acc.org_number) == {"923609016", "111111111"}
    eq = acc[acc.org_number == "923609016"].set_index(["fiscal_year", "basis"])
    assert bool(eq.loc[(2024, "consolidated"), "preferred"]) and not bool(eq.loc[(2024, "company"), "preferred"])
    assert bool(eq.loc[(2023, "company"), "preferred"])  # no consolidated account for 2023
    assert acc[acc.org_number == "111111111"].currency.iloc[0] == "NOK"


def test_resume_does_not_repeat_requests_and_404_is_not_an_error(home, monkeypatch):
    api = FakeBrreg({"923609016": unit()}, {})
    monkeypatch.setattr(wh_http, "get_bytes", api)
    uni = universe([{"firm_id": "A", "name": "Equinor", "orgnr": "923609016"}])
    assert ingest(home, ["no_brreg_accounts"], universe=uni, fetch=True)["no_brreg_accounts"] == "ok"
    n = len(api.calls)
    assert ingest(home, ["no_brreg_accounts"], universe=uni, fetch=True)["no_brreg_accounts"] == "ok"
    assert len(api.calls) == n
    cw = pd.read_parquet(home.processed / "no_brreg_crosswalk.parquet")
    assert cw.accounts_status.iloc[0] == "none"
    assert len(pd.read_parquet(home.processed / "no_brreg_accounts.parquet")) == 0


def test_http_error_stops_with_progress_saved_and_no_url_in_message(home, monkeypatch):
    class Flaky(FakeBrreg):
        def __call__(self, url, **kw):
            if "regnskapsregisteret" in url and url.endswith("222222222"):
                raise urllib.error.HTTPError(url, 429, "slow", {}, io.BytesIO(b""))
            return super().__call__(url, **kw)

    units = {"111111111": unit("111111111", "A AS"), "222222222": unit("222222222", "B AS")}
    api = Flaky(units, {"111111111": [account("111111111", kind="SELSKAP")], "222222222": []})
    monkeypatch.setattr(wh_http, "get_bytes", api)
    uni = universe([{"firm_id": "A", "name": "A", "org_number": "111111111"}, {"firm_id": "B", "name": "B", "org_number": "222222222"}])
    out = ingest(home, ["no_brreg_accounts"], universe=uni, fetch=True)["no_brreg_accounts"]
    assert out.startswith("unavailable") and "429" in out and "data.brreg.no" not in out
    state = json.loads((home.raw("no_brreg_accounts") / "state.json").read_text(encoding="utf-8"))
    assert state["accounts"] == {"111111111": "ok"}  # the first firm is kept
    api.fail = None
    api.accounts["222222222"] = [account("222222222", kind="SELSKAP", rid=9)]
    monkeypatch.setattr(wh_http, "get_bytes", FakeBrreg(units, api.accounts))
    assert ingest(home, ["no_brreg_accounts"], universe=uni, fetch=True)["no_brreg_accounts"] == "ok"
    assert set(pd.read_parquet(home.processed / "no_brreg_accounts.parquet").org_number) == {"111111111", "222222222"}


def test_network_failure_and_non_json_stop(home, monkeypatch):
    uni = universe([{"firm_id": "A", "name": "A", "org_number": "111111111"}])
    monkeypatch.setattr(wh_http, "get_bytes", FakeBrreg({}, {}, fail=urllib.error.URLError("boom")))
    out = ingest(home, ["no_brreg_accounts"], universe=uni, fetch=True)["no_brreg_accounts"]
    assert out.startswith("unavailable") and "URLError" in out
    monkeypatch.setattr(wh_http, "get_bytes", lambda url, **kw: b"<html>maintenance</html>")
    assert "not JSON" in ingest(home, ["no_brreg_accounts"], universe=uni, fetch=True)["no_brreg_accounts"]
