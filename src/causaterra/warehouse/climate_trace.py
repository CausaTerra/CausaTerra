"""
causaterra.warehouse.climate_trace
`climate_trace_facilities` (`tier="scoped"`, `redistribution="open"`): asset-level (facility) emissions from the Climate TRACE v6
API, for the countries of the target universe, written to the entity spine (`entities/facilities.parquet`) and to two tables:
`climate_trace_facility_years.parquet` (one row per facility and year) and `climate_trace_facility_owners.parquet`.

Terms (climatetrace.org/terms, read 2026-12-16): CC BY 4.0 for the emissions data and metadata, "with the exception of external
datasets": country-level estimates for some sectors from EDGAR, FAOSTAT and CEDS, and source-level estimates for some
"Other manufacturing" sources from the European PRTR, US EPA FLIGHT and the Israel PRTR. Those carry their own terms, and the API
does not mark which rows they are (`ReportingEntity` is "climate-trace" for all), so every row of the sub-sector
`other-manufacturing` gets `external_terms = True` and a deposit should leave those rows out unless their terms are checked.
Ownership data can also come from external sources; owners are therefore a separate table. The API is a beta service that asks
users to keep volume low, so requests are one per second and the source needs a universe (`country_iso3` or `iso3` column).

What is fetched: for each country, sector and year, the asset list (`/v6/assets?countries=&sectors=&year=&limit=&offset=`). The
facility-like sectors are `power`, `manufacturing`, `fossil-fuel-operations`, `mineral-extraction` and `waste`. The others
(agriculture, forestry and land use, buildings, transportation) are administrative areas, grid cells and routes, not facilities,
and are not fetched. The response does not say which year its emissions summary is for; with `year` given it is that year
(checked 2026-12-16: the quantities change with `year`, 2027 returns no assets, 2019 returns none either), so the requested year
is recorded. The default years are 2021 (the first with data) to last calendar year; this year's figures are not requested.

Fields the API marks "license restricted" become missing values and set `fields_restricted`. The response also carries a
`Thumbnail` URL with a third-party map token; it is dropped before anything is saved.

Not retried: any HTTP or network error stops the run with the finished country-sector-years kept (`state.json`), and a
re-run resumes. Error messages carry the status only.
"""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse
from datetime import date
from pathlib import Path

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited

API = "https://api.climatetrace.org/v6"
FACILITY_SECTORS = ("power", "manufacturing", "fossil-fuel-operations", "mineral-extraction", "waste")
FIRST_YEAR = 2021
PAGE = 1000
RESTRICTED = "license restricted"
EXTERNAL_SUBSECTORS = frozenset({"other-manufacturing"})
ID_PREFIX = "CT:"
YEAR_COLUMNS = [
    "climate_trace_id", "year", "country_iso3", "ct_sector", "sector_code", "co2e_100yr_t", "activity", "activity_units", "capacity",
    "capacity_units", "capacity_factor", "emissions_factor", "emissions_factor_units", "confidence_co2e", "fields_restricted", "external_terms",
]
OWNER_COLUMNS = ["climate_trace_id", "company_id", "company_name"]


def _clean(v: object) -> object:
    return None if isinstance(v, str) and v.strip().lower() == RESTRICTED else v


def sanitise_asset(asset: dict) -> dict:
    """The asset without `Thumbnail` (it embeds a map-service access token)."""
    return {k: v for k, v in asset.items() if k != "Thumbnail"}


def _confidence(asset: dict, year: int) -> str | None:
    for entry in asset.get("Confidence") or []:
        rows = entry.get(str(year)) if isinstance(entry, dict) else None
        if rows:
            return rows[0].get("total_co2e_100yrgwp")
    return None


def parse_assets(assets: list[dict], *, ct_sector: str, year: int) -> tuple[list[dict], list[dict], list[dict]]:
    """`(facilities, facility-years, owners)` rows for the assets of one country-sector-year page set."""
    fac, yrs, own = [], [], []
    for a in assets:
        cid = str(a["Id"])
        geom = ((a.get("Centroid") or {}).get("Geometry")) or [None, None]
        lon, lat = (geom + [None, None])[:2]
        sub = a.get("Sector")
        summary = next((e for e in (a.get("EmissionsSummary") or []) if e.get("Gas") == "co2e_100yr"), None)
        restricted = bool(summary) and any(isinstance(v, str) and v.strip().lower() == RESTRICTED for v in summary.values())
        fac.append({"facility_id": ID_PREFIX + cid, "climate_trace_id": cid, "name": a.get("Name"), "lat": lat, "lon": lon,
                    "country_iso3": a.get("Country"), "grid_zone": None, "sector_code": sub, "asset_type": a.get("AssetType") or None,
                    "ct_sector": ct_sector, "external_terms": sub in EXTERNAL_SUBSECTORS})
        s = summary or {}
        yrs.append({"climate_trace_id": cid, "year": year, "country_iso3": a.get("Country"), "ct_sector": ct_sector, "sector_code": sub,
                    "co2e_100yr_t": _clean(s.get("EmissionsQuantity")), "activity": _clean(s.get("Activity")), "activity_units": _clean(s.get("ActivityUnits")),
                    "capacity": _clean(s.get("Capacity")), "capacity_units": _clean(s.get("CapacityUnits")), "capacity_factor": _clean(s.get("CapacityFactor")),
                    "emissions_factor": _clean(s.get("EmissionsFactor")), "emissions_factor_units": _clean(s.get("EmissionsFactorUnits")),
                    "confidence_co2e": _confidence(a, year), "fields_restricted": restricted, "external_terms": sub in EXTERNAL_SUBSECTORS})
        for o in a.get("Owners") or []:
            own.append({"climate_trace_id": cid, "company_id": o.get("CompanyId"), "company_name": o.get("CompanyName")})
    return fac, yrs, own


def _iso3_from(universe: pd.DataFrame) -> list[str]:
    col = next((c for c in ("country_iso3", "iso3") if c in universe.columns), None)
    if col is None:
        raise SourceUnavailable("climate_trace_facilities: the universe needs a country_iso3 (or iso3) column")
    codes = universe[col].dropna().astype(str).str.strip().str.upper()
    return sorted({c for c in codes if len(c) == 3 and c.isalpha()})


@register_source
class ClimateTraceFacilities(_RateLimited):
    name = "climate_trace_facilities"
    provider = "Climate TRACE v6 API (api.climatetrace.org), assets"
    pillar = ("general", "carbon_accounting", "climate")
    unit_key = "facility"
    frequency = "year"
    licence = "CC BY 4.0, except external datasets (climatetrace.org/terms, read 2026-12-16)"
    attribution = "Climate TRACE (climatetrace.org), CC BY 4.0; rows flagged external_terms=True come from external datasets with their own terms"
    redistribution = "open"
    tier = "scoped"
    outputs = ("climate_trace_facility_years.parquet", "climate_trace_facility_owners.parquet")
    min_interval = 1.0
    sectors = FACILITY_SECTORS
    first_year = FIRST_YEAR

    def last_year(self) -> int:
        return date.today().year - 1

    # -- fetch
    def _get_json(self, path: str, params: dict[str, object]) -> object:
        self._throttle()
        url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
        try:
            return json.loads(http.get_bytes(url, timeout=120).decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise SourceUnavailable(f"{self.name}: HTTP {exc.code}; stopped, finished parts kept; re-run to resume") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}); stopped, finished parts kept; re-run to resume") from None

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        uni = self.target_universe(home)
        if uni is None or uni.empty:
            raise SourceUnavailable(f"{self.name}: pass --universe <file> with a country_iso3 column")
        wanted = _iso3_from(uni)
        if not wanted:
            raise SourceUnavailable(f"{self.name}: the universe has no usable country_iso3 values")
        raw = home.raw(self.name)
        raw.mkdir(parents=True, exist_ok=True)
        state_path = raw / "state.json"
        state = {} if refresh or not state_path.exists() else json.loads(state_path.read_text(encoding="utf-8"))
        done: set[str] = set(state.get("done", []))

        known = self._get_json("definitions/countries", {})
        valid = {c["alpha3"] for c in known if isinstance(c, dict) and "alpha3" in c}
        countries = [c for c in wanted if c in valid]
        skipped = [c for c in wanted if c not in valid]
        written: list[Path] = []
        for iso in countries:
            for sector in self.sectors:
                for year in range(self.first_year, self.last_year() + 1):
                    key = f"{iso}|{sector}|{year}"
                    dest = raw / f"{iso}_{sector}_{year}.json.gz"
                    if key in done and dest.exists():
                        written.append(dest)
                        continue
                    assets: list[dict] = []
                    offset = 0
                    while True:
                        page = self._get_json("assets", {"countries": iso, "sectors": sector, "year": year, "limit": PAGE, "offset": offset})
                        batch = page.get("assets", []) if isinstance(page, dict) else None
                        if batch is None:
                            raise SourceUnavailable(f"{self.name}: unexpected answer for {iso} {sector} {year}; stopped, finished parts kept")
                        assets.extend(sanitise_asset(a) for a in batch)
                        if len(batch) < PAGE:
                            break
                        offset += PAGE
                    tmp = dest.with_name(dest.name + ".part")
                    tmp.write_bytes(gzip.compress(json.dumps(assets).encode("utf-8"), mtime=0))
                    tmp.replace(dest)
                    done.add(key)
                    state_path.write_text(json.dumps({"done": sorted(done), "not_in_climate_trace": skipped}), encoding="utf-8")
                    written.append(dest)
        state_path.write_text(json.dumps({"done": sorted(done), "not_in_climate_trace": skipped}), encoding="utf-8")
        if not written:
            raise SourceUnavailable(f"{self.name}: none of {wanted} is a country Climate TRACE knows")
        return written

    # -- build
    def build(self, home: DataHome) -> list[Path]:
        raw = home.raw(self.name)
        facilities, years, owners = [], [], []
        for path in sorted(raw.glob("*_*_*.json.gz")):
            iso, sector, year = path.name[: -len(".json.gz")].split("_")
            assets = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
            f, y, o = parse_assets(assets, ct_sector=sector, year=int(year))
            facilities += f
            years += y
            owners += o
        if not years:
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); run with a universe first")
        fac = pd.DataFrame(facilities).drop_duplicates("facility_id", keep="last")
        yrs = pd.DataFrame(years, columns=YEAR_COLUMNS).drop_duplicates(["climate_trace_id", "year"], keep="last")
        own = pd.DataFrame(owners, columns=OWNER_COLUMNS).drop_duplicates().reset_index(drop=True)

        existing = home.read_entity("facilities") if home.entity_path("facilities").exists() else None
        if existing is not None:
            existing = existing[~existing["facility_id"].astype(str).str.startswith(ID_PREFIX)]  # other sources' facilities stay
            fac = pd.concat([existing, fac], ignore_index=True)
        home.write_entity("facilities", fac)
        return [write_table_file(yrs.reset_index(drop=True), home.processed / self.outputs[0]), write_table_file(own, home.processed / self.outputs[1])]


__all__ = ["ClimateTraceFacilities", "parse_assets", "sanitise_asset", "FACILITY_SECTORS"]
