"""
causaterra.packs.carbon_accounting.sources.benchmarks
Open physical benchmarks for Scope 3 (open substitutes for commercial LCA databases):

- `open_lca_physical_factors`: physical-unit factors by Scope 3 category from UK DESNZ
  factors, EXIOBASE hybrid MR-HIOT emission extensions over principal production, and
  USEEIO supply-chain factors by sector group
- `exiobase_leontief_benchmarks`: jurisdiction x sector-group upstream multipliers and
  tCO2e/MWh from EXIOBASE 2024 Leontief GHG shares and energy intensities (staged tables)
- `climate_trace_baselines`: Climate TRACE v6 country emissions, 2022-2024

Jurisdiction-to-region maps are module tables; extend them when the universe grows.
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

from causaterra.warehouse.home import DataHome
from causaterra.warehouse.http import user_agent
from causaterra.warehouse.sources import Source, register_source
from causaterra.warehouse.staged import StagedSource

# Climate TRACE country codes per jurisdiction (the EU by its largest economies).
CLIMATE_TRACE_ISO3: dict[str, list[str]] = {
    "United Kingdom": ["GBR"],
    "Australia": ["AUS"],
    "Japan": ["JPN"],
    "Canada": ["CAN"],
    "Brazil": ["BRA"],
    "Singapore": ["SGP"],
    "Malaysia": ["MYS"],
    "Hong Kong": ["HKG"],
    "European Union": ["DEU", "FRA", "NLD"],
}
# EXIOBASE regions per jurisdiction (WA = rest of Asia-Pacific).
EXIOBASE_REGIONS: dict[str, list[str]] = {
    "United Kingdom": ["GB"],
    "Australia": ["AU"],
    "Japan": ["JP"],
    "Canada": ["CA"],
    "Brazil": ["BR"],
    "Singapore": ["WA"],
    "Malaysia": ["WA"],
    "Hong Kong": ["WA"],
    "European Union": ["DE", "FR", "NL", "IT", "ES", "SE", "DK", "FI", "BE", "AT"],
}
EXIOBASE_SECTOR_GROUPS: dict[str, str] = {
    "Basic Materials": "iron|steel|aluminium|cement|chemical|mining|metal|copper|pulp",
    "Energy & Utilities": "petroleum|gas|coal|electricity|steam|power",
    "Manufacturing": "manufactur|motor|machinery|electronic|aerospace|equipment",
    "Transportation & Logistics": "transport|air|sea|water|rail|freight",
    "Agribusiness & Food": "food|meat|dairy|beverage|crop|wheat|sugar|fish",
    "Retail & Apparel": "retail|textile|wearing|apparel|leather|trade",
    "Financials": "financial|bank|insurance|real estate",
}
USEEIO_SECTOR_GROUPS: dict[str, str] = {
    "Basic Materials": "iron|steel|alumin|cement|chemical|mining|metal|copper|pulp",
    "Energy & Utilities": "petroleum|gas|coal|electric|power|utilit",
    "Manufacturing": "manufactur|motor|machinery|electronic|aerospace|equipment",
    "Transportation & Logistics": "transport|air|sea|water|rail|freight|trucking",
    "Agribusiness & Food": "farming|food|meat|dairy|beverage|crop|wheat|sugar|fish",
    "Retail & Apparel": "retail|textile|apparel|leather|clothing|store",
    "Financials": "financial|bank|insurance|real estate|securities",
}
# (Scope 3 category, activity group, output unit, DESNZ Level 1 pattern, input UOM, scale to tonnes)
DESNZ_SPECS = [
    (3, "Electricity WTT + T&D", "MWh", "WTT- electricity|Transmission and distribution", "kwh", 1.0),
    (4, "Freight transport (road/rail/sea)", "tkm", "Freighting goods|HGV|Rail|Cargo ship", "tonne.km", 0.001),
    (5, "Waste disposal", "tonnes", "Waste disposal", "tonnes", 0.001),
    (6, "Business travel (air/rail)", "pkm", "Business travel- air|Business travel- land", "passenger.km", 0.001),
]
EXIOBASE_ACTIVITY_GROUPS = [
    (1, "Purchased Goods (Raw Materials/Manufacturing)", "tonnes", "manufactur|steel|cement|chemical|food|textile"),
    (10, "Processing of Sold Products", "tonnes", "iron|steel|aluminium|pulp|refin"),
]


def _summary(cat, desc, unit, values: pd.Series, source: str, scale: float | None = None) -> dict:
    # Scale after averaging (not before), so results match to the last digit.
    mean, median = values.mean(), values.median()
    if scale is not None:
        mean, median = mean * scale, median * scale
    return {
        "scope3_cat": cat,
        "activity_group": desc,
        "physical_unit": unit,
        "mean_tco2e_per_unit": float(mean),
        "median_tco2e_per_unit": float(median),
        "n_factors": len(values),
        "source": source,
    }


@register_source
class OpenLCAPhysicalFactors(StagedSource):
    name = "open_lca_physical_factors"
    provider = "Derived from UK DESNZ factors, EXIOBASE 3 hybrid MR-HIOT and USEEIO v1.4"
    pillar = ("carbon_accounting", "lcsa")
    unit_key = "sector"
    frequency = "year"
    licence = "CC-BY-SA-4.0 / OGL-UK-3.0 / US Public Domain"
    redistribution = "open"
    depends_on = ("uk_desnz_factors", "exiobase_hiot_extensions", "useeio_factors")
    optional_reference_files = ("MR_HIOT_2011_v3_3_18_principal_production.csv",)
    outputs = ("open_lca_physical_factors.csv",)
    desnz_year = 2026

    def desnz(self, home: DataHome) -> pd.DataFrame:
        path = home.processed / f"uk_desnz_{self.desnz_year}_factors.csv"
        if not path.exists():
            return pd.DataFrame()
        d = pd.read_csv(path, low_memory=False)
        d["factor"] = pd.to_numeric(d[f"GHG Conversion Factor {self.desnz_year}"], errors="coerce")
        d = d.dropna(subset=["factor"])
        rows = []
        for cat, desc, unit, pat, uom, scale in DESNZ_SPECS:
            sub = d[d["Level 1"].astype(str).str.contains(pat, case=False, na=False) & (d["UOM"].astype(str).str.lower() == uom)]
            if not sub.empty:
                rows.append(_summary(cat, desc, unit, sub["factor"], f"UK_DESNZ_{self.desnz_year}", scale=scale))
        return pd.DataFrame(rows)

    def exiobase(self, home: DataHome) -> pd.DataFrame:
        ex_path = home.processed / "exiobase_hiot_emiss_act.csv"
        pp_path = self.reference_path(home, self.optional_reference_files[0])
        if not (ex_path.exists() and pp_path.exists()):
            return pd.DataFrame()
        ex = pd.read_csv(ex_path, low_memory=False)
        pp = pd.read_csv(pp_path, low_memory=False)
        act_names = ex.iloc[0, 3:]
        co2 = ex[ex[ex.columns[0]].astype(str).str.contains("Carbon dioxide|CO2|Methane|CH4", case=False, na=False)]
        if co2.empty:
            return pd.DataFrame()
        vals = pd.to_numeric(co2.iloc[:, 3:].apply(pd.to_numeric, errors="coerce").sum(axis=0), errors="coerce")
        pp_units = pp.iloc[6, :].astype(str).values
        pp_out = pd.to_numeric(pp.iloc[7, :], errors="coerce").values
        intensity = np.where((pp_out > 0) & (vals.values > 0), vals.values / pp_out, np.nan)
        df = pd.DataFrame({"activity": act_names.values, "pp_unit": pp_units, "intensity": intensity})
        df = df[df["intensity"].notna() & (df["pp_unit"] == "tonnes")]
        rows = []
        for cat, desc, unit, pat in EXIOBASE_ACTIVITY_GROUPS:
            sub = df[df["activity"].astype(str).str.contains(pat, case=False, na=False)]
            if not sub.empty:
                rows.append(_summary(cat, desc, unit, sub["intensity"], "EXIOBASE_3_3_18_HIOT"))
        return pd.DataFrame(rows)

    def useeio(self, home: DataHome) -> pd.DataFrame:
        path = home.processed / "useeio_v1_4_factors.csv"
        if not path.exists():
            return pd.DataFrame()
        u = pd.read_csv(path, low_memory=False)
        col = "Supply Chain Emission Factors with Margins"
        if col not in u.columns or "2017 NAICS Title" not in u.columns:
            return pd.DataFrame()
        u["factor_t_per_usd"] = pd.to_numeric(u[col], errors="coerce") / 1000.0  # kg CO2e/USD -> t/USD
        u = u.dropna(subset=["factor_t_per_usd"])
        rows = []
        for grp, pat in USEEIO_SECTOR_GROUPS.items():
            sub = u[u["2017 NAICS Title"].astype(str).str.contains(pat, case=False, na=False)]
            if not sub.empty:
                rows.append(_summary(1, f"USEEIO Supply Chain ({grp})", "USD_2024", sub["factor_t_per_usd"], "USEEIO_v1_4"))
        return pd.DataFrame(rows)

    def parse(self, home: DataHome) -> list[Path]:
        out = home.processed / self.outputs[0]
        pd.concat([self.desnz(home), self.exiobase(home), self.useeio(home)], ignore_index=True).to_csv(out, index=False)
        return [out]


@register_source
class EXIOBASELeontiefBenchmarks(StagedSource):
    name = "exiobase_leontief_benchmarks"
    provider = "EXIOBASE 3 (v3.11.2, 2024): Leontief GHG shares and energy intensities per region x sector"
    pillar = ("carbon_accounting", "lcsa")
    unit_key = "sector"
    frequency = "year"
    licence = "CC-BY-SA-4.0"
    redistribution = "open"
    download_from = "tables computed from the EXIOBASE 3.11.2 monetary MRIO (theta1 GHG shares; energy per EUR)"
    reference_files = ("exiobase_2024_leontief_theta1.csv", "exiobase_2024_9800_sectors_lcsa.csv")
    outputs = ("exiobase_2024_leontief_benchmarks.csv",)

    def parse(self, home: DataHome) -> list[Path]:
        t1 = pd.read_csv(self.reference_path(home, self.reference_files[0]))
        lc = pd.read_csv(self.reference_path(home, self.reference_files[1]))[["region", "sector", "energy_mj_per_eur"]]
        df = t1.merge(lc, on=["region", "sector"], how="left")
        df["upstream_to_direct_mult"] = np.where(
            (df["theta1_ghg"] > 0.01) & (df["theta1_ghg"] < 1.0), (1.0 - df["theta1_ghg"]) / df["theta1_ghg"], np.nan
        )
        # 1 MWh = 3,600 MJ: (kgCO2e / MJ) x 3.6 = tCO2e / MWh
        df["tco2e_per_mwh"] = np.where(
            (df["energy_mj_per_eur"] > 0) & (df["total_ghg_kgco2e_per_eur"] > 0),
            3.6 * df["total_ghg_kgco2e_per_eur"] / df["energy_mj_per_eur"],
            np.nan,
        )
        rows = []
        for juris, regions in EXIOBASE_REGIONS.items():
            sub_r = df[df["region"].isin(regions)]
            for group, pat in EXIOBASE_SECTOR_GROUPS.items():
                sub = sub_r[sub_r["sector"].astype(str).str.contains(pat, case=False, na=False)]
                if not sub.empty:
                    rows.append(
                        {
                            "jurisdiction": juris,
                            "sector_group": group,
                            "leontief_upstream_mult_2024": float(sub["upstream_to_direct_mult"].median()),
                            "leontief_tco2e_per_mwh_2024": float(sub["tco2e_per_mwh"].median()),
                            "n_exiobase_cells": len(sub),
                        }
                    )
        out = home.processed / self.outputs[0]
        pd.DataFrame(rows).to_csv(out, index=False)
        return [out]


@register_source
class ClimateTraceBaselines(Source):
    name = "climate_trace_baselines"
    provider = "Climate TRACE v6 country emissions API (CC BY 4.0)"
    pillar = ("carbon_accounting", "climate", "lcsa")
    unit_key = "grid_region"
    frequency = "year"
    licence = "CC-BY-4.0"
    redistribution = "open"
    outputs = ("climatetrace_jurisdiction_baselines.csv",)
    since, to = 2022, 2024

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        raw = home.raw(self.name)
        files = []
        for isos in CLIMATE_TRACE_ISO3.values():
            for iso in isos:
                dest = raw / f"{iso}_{self.since}_{self.to}.json"
                if dest.exists() and not refresh:
                    files.append(dest)
                    continue
                url = f"https://api.climatetrace.org/v6/country/emissions?countries={iso}&since={self.since}&to={self.to}"
                req = urllib.request.Request(url, headers={"User-Agent": user_agent(), "Accept": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=15) as r:
                        dest.write_bytes(r.read())
                    files.append(dest)
                except Exception as exc:  # one country failing does not stop the rest
                    print(f"[{self.name}] {iso} skipped: {exc}")
        return files

    def build(self, home: DataHome) -> list[Path]:
        raw = home.raw(self.name)
        rows = []
        for juris, isos in CLIMATE_TRACE_ISO3.items():
            for iso in isos:
                path = raw / f"{iso}_{self.since}_{self.to}.json"
                if not path.exists():
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    for item in data:
                        em = item.get("emissions") or {}
                        rows.append(
                            {
                                "jurisdiction": juris,
                                "iso3": iso,
                                "year": item.get("year") or f"{self.since}-{self.to}",
                                "co2e_100yr": em.get("co2e_100yr"),
                                "co2": em.get("co2"),
                                "ch4": em.get("ch4"),
                            }
                        )
        out = home.processed / self.outputs[0]
        pd.DataFrame(rows).to_csv(out, index=False)
        return [out]
