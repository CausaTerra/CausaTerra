"""
Step 5b: `climate_trace_facilities`. Network mocked; the answer shapes follow the live v6 API read on 2026-12-16
(`/v6/definitions/countries`, `/v6/assets?countries=&sectors=&year=&limit=&offset=` -> `{"bbox": ..., "assets": [...]}`).
"""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pandas as pd
import pytest

from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse import climate_trace as ct
from causaterra.warehouse import http as wh_http
from causaterra.warehouse.climate_trace import parse_assets, sanitise_asset

TOKEN = "pk.SECRET-map-token"


def asset(i, *, sector="electricity-generation", owners=None, restricted=False, country="AUS", co2e=100.0):
    s = {"Gas": "co2e_100yr", "ActivityUnits": "license restricted" if restricted else "MWh", "Activity": None if restricted else 10,
         "EmissionsFactorUnits": "t per MWh", "CapacityUnits": "MW", "Capacity": 5, "CapacityFactor": 0.5, "EmissionsFactor": 1.0, "EmissionsQuantity": co2e}
    return {"Id": i, "Name": f"Plant {i}", "NativeId": f"N{i}", "Country": country, "Sector": sector, "AssetType": "coal", "ReportingEntity": "climate-trace",
            "EmissionsSummary": [s], "Owners": owners, "Confidence": [{"2023": [{"total_co2e_100yrgwp": "low"}]}, {"2024": [{"total_co2e_100yrgwp": "high"}]}],
            "Centroid": {"Geometry": [150.5, -32.4], "SRID": 4326}, "Thumbnail": f"https://api.mapbox.com/x?access_token={TOKEN}"}


class FakeAPI:
    def __init__(self, data, *, fail_on=None, countries=("AUS", "DEU")):
        self.data, self.fail_on, self.calls, self.countries = data, fail_on, [], countries

    def __call__(self, url, *, timeout=60):
        parsed = urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(parsed.query))
        self.calls.append((parsed.path, q))
        if parsed.path.endswith("definitions/countries"):
            return json.dumps([{"alpha3": c, "alpha2": c[:2], "name": c} for c in self.countries]).encode()
        key = (q["countries"], q["sectors"], int(q["year"]))
        if self.fail_on == key:
            raise urllib.error.HTTPError(url, 503, "busy", {}, None)
        rows = self.data.get(key, [])
        off, lim = int(q["offset"]), int(q["limit"])
        return json.dumps({"bbox": [0, 0, 0, 0], "assets": rows[off:off + lim]}).encode()


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr("causaterra.warehouse.spine._RateLimited._throttle", lambda self: None)
    monkeypatch.setattr(ct.ClimateTraceFacilities, "last_year", lambda self: 2024)
    monkeypatch.setattr(ct.ClimateTraceFacilities, "first_year", 2023)
    monkeypatch.setattr(ct.ClimateTraceFacilities, "sectors", ("power", "manufacturing"))


UNI = pd.DataFrame({"ticker": ["A", "B"], "country_iso3": ["aus", "ZZZ"]})


def test_parse_assets_columns_restricted_fields_confidence_owners_and_external_flag():
    a = [asset(1, owners=[{"CompanyId": "E1", "CompanyName": "AGL"}]), asset(2, restricted=True), asset(3, sector="other-manufacturing")]
    fac, yrs, own = parse_assets(a, ct_sector="power", year=2024)
    assert fac[0]["facility_id"] == "CT:1" and (fac[0]["lat"], fac[0]["lon"]) == (-32.4, 150.5) and fac[0]["grid_zone"] is None
    y = {r["climate_trace_id"]: r for r in yrs}
    assert y["1"]["year"] == 2024 and y["1"]["confidence_co2e"] == "high" and y["1"]["co2e_100yr_t"] == 100.0 and not y["1"]["fields_restricted"]
    assert y["2"]["fields_restricted"] and y["2"]["activity_units"] is None and y["2"]["co2e_100yr_t"] == 100.0  # restricted fields -> missing, quantity kept
    assert y["3"]["external_terms"] and not y["1"]["external_terms"]
    assert own == [{"climate_trace_id": "1", "company_id": "E1", "company_name": "AGL"}]
    assert parse_assets([{"Id": 9}], ct_sector="power", year=2024)[1][0]["co2e_100yr_t"] is None  # an asset without a summary


def test_sanitise_drops_the_map_token():
    s = sanitise_asset(asset(1))
    assert "Thumbnail" not in s and TOKEN not in json.dumps(s)


def test_fetch_build_pages_year_scope_unknown_country_and_no_token_on_disk(tmp_path, monkeypatch, fast):
    many = [asset(i) for i in range(1, ct.PAGE + 6)]  # two pages
    api = FakeAPI({("AUS", "power", 2023): many[:3], ("AUS", "power", 2024): many, ("AUS", "manufacturing", 2024): [asset(90000, sector="other-manufacturing")]})
    monkeypatch.setattr(wh_http, "get_bytes", api)
    home = DataHome(tmp_path)
    assert ingest(home, ["climate_trace_facilities"], universe=UNI, fetch=True)["climate_trace_facilities"] == "ok"
    asked = {(q["countries"], q["sectors"], q["year"]) for p, q in api.calls if p.endswith("/assets")}
    assert asked == {("AUS", s, str(y)) for s in ("power", "manufacturing") for y in (2023, 2024)}  # ZZZ never asked; years 2023..2024 only
    y = pd.read_parquet(home.processed / "climate_trace_facility_years.parquet")
    assert len(y[(y.year == 2024) & (y.ct_sector == "power")]) == ct.PAGE + 5  # both pages read
    assert y[y.climate_trace_id == "90000"].external_terms.all()
    fac = home.read_entity("facilities")
    assert fac.facility_id.is_unique and fac.facility_id.str.startswith("CT:").all()
    state = json.loads((home.raw("climate_trace_facilities") / "state.json").read_text())
    assert state["not_in_climate_trace"] == ["ZZZ"]
    for p in home.raw("climate_trace_facilities").rglob("*"):
        if p.is_file():
            body = gzip.decompress(p.read_bytes()) if p.suffix == ".gz" else p.read_bytes()
            assert TOKEN.encode() not in body


def test_error_stops_with_progress_kept_and_resume_skips_finished_parts(tmp_path, monkeypatch, fast):
    data = {("AUS", s, y): [asset(10 * y + (s == "power"))] for s in ("power", "manufacturing") for y in (2023, 2024)}
    api = FakeAPI(data, fail_on=("AUS", "manufacturing", 2023))
    monkeypatch.setattr(wh_http, "get_bytes", api)
    home = DataHome(tmp_path)
    status = ingest(home, ["climate_trace_facilities"], universe=UNI, fetch=True)["climate_trace_facilities"]
    assert status.startswith("unavailable") and "503" in status and "api.climatetrace" not in status
    raw = home.raw("climate_trace_facilities")
    assert sorted(p.name for p in raw.glob("*.json.gz")) == ["AUS_power_2023.json.gz", "AUS_power_2024.json.gz"]
    api2 = FakeAPI(data)
    monkeypatch.setattr(wh_http, "get_bytes", api2)
    assert ingest(home, ["climate_trace_facilities"], universe=UNI, fetch=True)["climate_trace_facilities"] == "ok"
    again = [(q["sectors"], q["year"]) for p, q in api2.calls if p.endswith("/assets")]
    assert ("power", "2023") not in again and ("manufacturing", "2023") in again


def test_build_keeps_other_sources_facilities_and_needs_a_country_column(tmp_path, monkeypatch, fast):
    home = DataHome(tmp_path)
    home.write_entity("facilities", pd.DataFrame({"facility_id": ["NGER:1"], "name": ["Other"], "lat": [0.0], "lon": [0.0], "country_iso3": ["AUS"], "grid_zone": [None], "sector_code": ["x"]}))
    monkeypatch.setattr(wh_http, "get_bytes", FakeAPI({("AUS", "power", 2024): [asset(1)]}))
    assert ingest(home, ["climate_trace_facilities"], universe=UNI, fetch=True)["climate_trace_facilities"] == "ok"
    assert set(home.read_entity("facilities").facility_id) == {"NGER:1", "CT:1"}
    assert ingest(home, ["climate_trace_facilities"], universe=UNI, fetch=True)["climate_trace_facilities"] == "ok"  # a rebuild does not duplicate
    assert home.read_entity("facilities").facility_id.is_unique
    bad = ingest(DataHome(tmp_path / "b"), ["climate_trace_facilities"], universe=pd.DataFrame({"ticker": ["A"]}), fetch=True)
    assert bad["climate_trace_facilities"].startswith("unavailable") and "country_iso3" in bad["climate_trace_facilities"]


def test_scoped_source_is_skipped_without_a_universe(tmp_path):
    assert ingest(DataHome(tmp_path), ["climate_trace_facilities"], fetch=True)["climate_trace_facilities"].startswith(("unavailable", "skipped"))
