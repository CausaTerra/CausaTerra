"""
Step 5b: `ember_yearly_electricity`, `au_nger_registered_corporations` and their pack helpers. Network mocked; the file
layouts follow the live files read on 2026-12-16 (Ember's yearly CSV; the CER csv and xlsx, the latter with note rows above
the header).
"""

from __future__ import annotations

import gzip
import io
import urllib.error

import pandas as pd
import pytest

from causaterra.packs.carbon_accounting.grid_intensity import jurisdiction_grid_intensity
from causaterra.packs.carbon_accounting.nger_link import link_nger_firms
from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse import http as wh_http
from causaterra.warehouse.nger import parse_nger, period_label

EMBER_CSV = (
    "Area,ISO 3 code,Year,Area type,Electricity source,Is aggregated source,Generation (TWh),Emissions (MtCO2e),Emissions intensity (gCO2e/kWh)\n"
    "France,FRA,2022,Country or economy,Total generation,True,500.0,25.0,50.0\n"
    "France,FRA,2022,Country or economy,Coal,False,10.0,9.0,900.0\n"
    "Germany,DEU,2022,Country or economy,Total generation,True,500.0,200.0,400.0\n"
    "Germany,DEU,2023,Country or economy,Total generation,True,450.0,150.0,333.0\n"
    "Australia,AUS,2023,Country or economy,Total generation,True,270.0,162.0,600.0\n"
)


def http_error(code):
    return urllib.error.HTTPError("https://x.example", code, "err", {}, None)


# ----------------------------------------------------------------------------- Ember
def test_ember_fetch_build_and_conditional_refetch(tmp_path, monkeypatch):
    calls = []

    def fake(url, *, timeout=60, headers=None):
        calls.append(dict(headers or {}))
        if headers and headers.get("If-None-Match") == '"v1"':
            raise http_error(304)
        return EMBER_CSV.encode(), {"etag": '"v1"', "last-modified": "Tue, 01 Dec 2026"}

    monkeypatch.setattr(wh_http, "get_with_headers", fake)
    home = DataHome(tmp_path)
    assert ingest(home, ["ember_yearly_electricity"])["ember_yearly_electricity"] == "ok"
    t = pd.read_parquet(home.processed / "ember_total_generation.parquet")
    assert set(t["area"]) == {"France", "Germany", "Australia"} and len(t) == 4  # only the Total generation rows
    assert t.loc[t.area == "Australia", "tco2e_per_mwh"].iloc[0] == pytest.approx(0.6)
    assert ingest(home, ["ember_yearly_electricity"])["ember_yearly_electricity"] == "ok"
    assert "If-None-Match" not in calls[0] and calls[1]["If-None-Match"] == '"v1"'  # second run asks only whether it changed
    assert len(list(home.raw("ember_yearly_electricity").glob("*.part"))) == 0


def test_ember_rejects_a_block_page_and_a_changed_layout(tmp_path, monkeypatch):
    monkeypatch.setattr(wh_http, "get_with_headers", lambda *a, **k: (b"<html>blocked</html>", {}))
    home = DataHome(tmp_path)
    assert ingest(home, ["ember_yearly_electricity"])["ember_yearly_electricity"].startswith("unavailable")
    assert not (home.raw("ember_yearly_electricity") / "release_generation_yearly_global.csv.gz").exists()

    monkeypatch.setattr(wh_http, "get_with_headers", lambda *a, **k: (b"Area,Year,Metric\nFrance,2022,x\n", {}))
    assert ingest(home, ["ember_yearly_electricity"])["ember_yearly_electricity"].startswith("unavailable")  # column check in build


def test_ember_http_error_names_the_status_only(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise http_error(503)

    monkeypatch.setattr(wh_http, "get_with_headers", boom)
    status = ingest(DataHome(tmp_path), ["ember_yearly_electricity"])["ember_yearly_electricity"]
    assert "503" in status and "http" not in status.lower().replace("http 503", "")


def test_grid_intensity_unweighted_mean_summed_generation_and_missing_areas():
    t = pd.read_csv(io.StringIO(EMBER_CSV))
    t = t[t["Electricity source"] == "Total generation"].rename(
        columns={"Area": "area", "Year": "year", "Generation (TWh)": "generation_twh"})
    t["tco2e_per_mwh"] = t["Emissions intensity (gCO2e/kWh)"] / 1000
    out = jurisdiction_grid_intensity(t, {"EU": ["France", "Germany"], "Hong Kong": ["Hong Kong"], "Australia": ["Australia"]})
    eu22 = out[(out.jurisdiction == "EU") & (out.year == 2022)].iloc[0]
    assert eu22.ember_tco2e_per_mwh == pytest.approx((0.05 + 0.4) / 2) and eu22.ember_generation_twh == 1000.0
    assert set(out.jurisdiction) == {"EU", "Australia"}  # nothing invented for an area Ember does not cover
    assert list(jurisdiction_grid_intensity(t, {"EU": ["France", "Germany"]}, first_year=2023).year) == [2023]


# ----------------------------------------------------------------------------- NGER
CER_CSV = (
    "Organisation name,Identifying details,Total scope 1 emissions (t CO2-e),Total scope 2 emissions (t CO2-e),Net energy consumed (GJ),Important notes\n"
    'AGL ENERGY LIMITED,74 115 061 375,"30,439,497","247,661","233,755,617",-\n'
    "ZERO PTY LTD,11 111 111 111,0,0,0,-\n"
).encode("cp1252")


def cer_xlsx() -> bytes:
    rows = [["Greenhouse and energy information by registered corporation 2019-20", None, None, None, None, None],
            ["The information is shown with the organisation name and identifying details (ABN or ACN) ...", None, None, None, None, None],
            ["Data as at 25/02/2021", None, None, None, None, None],
            ["Organisation name", "Identifying details", "Total scope 1 emissions (t CO2-e)", "Total scope 2 emissions (t CO2-e)", "Net energy consumed (GJ)", "Important notes"],
            ["AGL ENERGY LIMITED", "74 115 061 375", 42227180, 512404, 327755307, "-"]]
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, header=False, index=False)
    return buf.getvalue()


def test_parse_nger_csv_with_thousands_separators_and_xlsx_with_note_rows():
    c = parse_nger(CER_CSV, 2025)
    assert c.loc[0, "scope1_tco2e"] == 30439497.0 and c.loc[0, "energy_gj"] == 233755617.0 and c.loc[0, "abn"] == "74115061375"
    assert c.loc[1, "scope1_tco2e"] == 0.0  # a reported zero stays a zero
    x = parse_nger(cer_xlsx(), 2020)
    assert len(x) == 1 and x.loc[0, "organisation"] == "AGL ENERGY LIMITED" and x.loc[0, "scope2_tco2e"] == 512404.0 and x.loc[0, "period"] == "2019-20"
    with pytest.raises(ValueError):
        parse_nger(b"<html>nope</html>", 2020)
    assert period_label(2025) == "2024-25"


def test_nger_fetch_tries_both_names_skips_missing_periods_and_resumes(tmp_path, monkeypatch):
    seen = []

    def fake(url, *, timeout=60):
        seen.append(url.rsplit("corporation-", 1)[1])
        if url.endswith("2024-25-0"):
            return CER_CSV
        if url.endswith("2023-24"):
            return cer_xlsx()
        raise http_error(404)

    monkeypatch.setattr(wh_http, "get_bytes", fake)
    monkeypatch.setattr("causaterra.warehouse.spine._RateLimited._throttle", lambda self: None)
    home = DataHome(tmp_path)
    assert ingest(home, ["au_nger_registered_corporations"])["au_nger_registered_corporations"] == "ok"
    raw = home.raw("au_nger_registered_corporations")
    assert sorted(p.name for p in raw.iterdir()) == ["2023-24.xlsx", "2024-25.csv"]
    t = pd.read_parquet(home.processed / "au_nger_corporations.parquet")
    assert sorted(t.fiscal_year.unique()) == [2024, 2025]
    n = len(seen)
    ingest(home, ["au_nger_registered_corporations"])
    assert not any(s in ("2024-25-0", "2023-24") for s in seen[n:])  # saved periods are not downloaded again


def test_nger_stops_on_server_error_keeping_what_is_saved(tmp_path, monkeypatch):
    def fake(url, *, timeout=60):
        if "2019-20" in url:
            raise http_error(500)
        if "2018-19" in url and url.endswith("-0"):
            return CER_CSV
        raise http_error(404)

    monkeypatch.setattr(wh_http, "get_bytes", fake)
    monkeypatch.setattr("causaterra.warehouse.spine._RateLimited._throttle", lambda self: None)
    home = DataHome(tmp_path)
    status = ingest(home, ["au_nger_registered_corporations"])["au_nger_registered_corporations"]
    assert status.startswith("unavailable") and "500" in status and "cer.gov.au" not in status
    assert [p.name for p in home.raw("au_nger_registered_corporations").iterdir()] == ["2018-19.csv"]


def corp_frame():
    return pd.DataFrame({
        "fiscal_year": [2022, 2023, 2023, 2023, 2023],
        "organisation": ["AGL ENERGY LIMITED", "AGL ENERGY LIMITED", "SHARED PTY LTD", "SHARED LIMITED", "OTHER LTD"],
        "abn": ["74115061375", "74115061375", "1", "2", "3"],
        "scope1_tco2e": [10.0, 20.0, 5.0, 6.0, 7.0], "scope2_tco2e": [1.0, 2.0, 0.0, 0.0, 0.0],
        "energy_gj": [3600.0, 0.0, 10.0, 10.0, 10.0]})


def test_link_by_unique_exact_name_converts_gj_and_drops_ambiguous_names():
    uni = pd.DataFrame({"ticker": ["AGL.AX", "SH.AX", "SH2.AX", "OTH.AX"], "name": ["AGL Energy", "Shared", "Shared Ltd", "Other"]})
    out = link_nger_firms(corp_frame(), uni).set_index(["ticker", "year"])
    assert out.loc[("AGL.AX", 2022), "nger_energy_mwh"] == pytest.approx(1000.0)  # 3600 GJ / 3.6
    assert pd.isna(out.loc[("AGL.AX", 2023), "nger_energy_mwh"])  # zero energy is not a figure
    assert out.loc[("AGL.AX", 2023), "nger_scope1_tco2e"] == 20.0
    assert "SH.AX" not in out.index.get_level_values(0) and "SH2.AX" not in out.index.get_level_values(0)  # two firms share one name
    assert ("OTH.AX", 2023) in out.index


def test_link_by_abn_beats_name_and_never_matches_substrings():
    uni = pd.DataFrame({"ticker": ["X.AX", "AG.AX"], "name": ["Something else", "AGL"], "abn": ["74 115 061 375", None]})
    out = link_nger_firms(corp_frame(), uni)
    assert set(out.ticker) == {"X.AX"}  # ABN link; "AGL" is a substring of "AGL ENERGY", not an exact name
    assert sorted(out.year) == [2022, 2023]


# ----------------------------------------------------------------------------- REIT floor area
def test_floor_area_text_rule_units_thresholds_and_later_matches():
    from causaterra.packs.carbon_accounting.floor_area import extract_floor_area_m2 as ex

    assert ex("Total gross leasable area of 1,234,567 sqm across the portfolio") == 1_234_567.0
    assert ex("floor area: 2.5 million m²") == 2_500_000.0
    assert ex("Floor area 1,000,000 sq ft") == pytest.approx(92_903.0)
    assert ex("Europe retail: TIC &gt; 50 Mn or GLA &gt; 10,000 sqm") is None  # a size threshold, not an area (as in a report footnote)
    assert ex("GLA over 10,000 sqm. Total GLA 800,000 sqm.") == 800_000.0  # the threshold is skipped, the later figure used
    assert ex("floor area 500 m2") is None  # below the plausibility floor
    assert ex("no area stated") is None


def test_reit_floor_area_reads_esef_and_skips_other_tickers_and_damaged_files(tmp_path):
    import zipfile

    from causaterra.packs.carbon_accounting import reit_floor_area

    esef = tmp_path / "esef"
    esef.mkdir()
    for name, body in (("AAA_2024.zip", "<p>GLA &gt; 10,000 sqm</p><p>Total floor area 900,000 sqm</p>"), ("BBB_2024.zip", "<p>floor area 700,000 sqm</p>")):
        with zipfile.ZipFile(esef / name, "w") as zf:
            zf.writestr("report.xhtml", body)
    (esef / "AAA_2023.zip").write_bytes(b"not a zip")
    out = reit_floor_area(["AAA"], esef_dir=esef)
    assert out[["ticker", "year", "reit_floor_area_m2"]].values.tolist() == [["AAA", 2024, 900_000.0]]
    assert out.attrs["unreadable"] == 1 and out.source.iloc[0] == "ESEF:AAA_2024.zip"
    assert reit_floor_area(["AAA"], esef_dir=tmp_path / "missing").empty
