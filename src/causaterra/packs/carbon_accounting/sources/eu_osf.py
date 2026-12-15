"""
causaterra.packs.carbon_accounting.sources.eu_osf
European corporate sustainability indicators from the OSF corporate-sustainability-tracker
(ESRS-aligned E1-4/E1-5/E1-6 and ESRS 2 GOV indicators, 2014-2023), mapped onto the data
home's firm universe, cleaned, and benchmarked against an independent extraction of 2022
corporate emission reports.

- `eu_osf`: crosswalk (universe EU firms -> OSF firm ids/ISINs), long indicators, firm-year panel
- `eu_osf_clean`: unit-filtered firm-year panel with within-firm scale-jump flags
- `eu_emission_reports_benchmark`: 2022 Scope 1/3 comparison with the Hugging Face dataset
  nopperl/corporate-emission-reports (EuroStoxx subset)
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import numpy as np
import pandas as pd

from causaterra.warehouse.home import DataHome
from causaterra.warehouse.http import download
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source
from causaterra.warehouse.staged import StagedSource

OSF_FILES = {  # file -> (OSF download URL, minimum plausible size in bytes)
    "osf_companies.csv": ("https://osf.io/download/mpts4/", 10_000),
    "osf_indicator_metadata.csv": ("https://osf.io/download/nbd53/", 10_000),
    "osf_esg_indicators_postprocessed.csv": ("https://osf.io/download/p5wqa/", 100_000_000),
}
TARGET_DISCL_REQS = {"E1-5", "E1-6", "E1-4", "ESRS2.GOV"}
EU_JURISDICTION = "European Union"
CORE_LABELS = {
    "Gross Scope 1 greenhouse gas emissions": ("scope1_tco2e", "tCO2e"),
    "Gross Scope 3 greenhouse gas emissions": ("scope3_tco2e", "tCO2e"),
    "Location-based greenhouse gas emissions": ("scope2_loc_tco2e", "tCO2e"),
    "Market-based greenhouse gas emissions": ("scope2_mkt_tco2e", "tCO2e"),
    "Energy consumption related to own operations": ("energy_total_mwh", "MWh"),
    "Energy consumption from fossil sources": ("energy_fossil_mwh", "MWh"),
    "Energy consumption from renewable sources": ("energy_renewable_mwh", "MWh"),
}
# Names that do not normalise to the provider's name.
OSF_NAME_ALIASES = {
    "lvmh": "lvmhmoethennessylouisvuitton",
    "saintgobain": "compagniedesaintgobain",
    "munichre": "munichre",
    "hannoverre": "hannoverruck",
    "deutschepost": "dhl",
    "infineontechnologies": "infineon",
    "eurofinsscientific": "eurofins",
    "daimlertruck": "daimlertruck",
}


def norm_company_name(name: object) -> str:
    """ASCII, lower-case, legal-form words removed, alphanumerics only."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"\b(se|ag|sa|nv|plc|group|holding|holdings|corp|inc|compagnie|de)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def _norm_plain(s: object) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]", "", s)


EU_ISO3 = frozenset(
    {
        "AUT", "BEL", "BGR", "HRV", "CYP", "CZE", "DNK", "EST", "FIN", "FRA", "DEU", "GRC",
        "HUN", "IRL", "ITA", "LVA", "LTU", "LUX", "MLT", "NLD", "POL", "PRT", "ROU", "SVK",
        "SVN", "ESP", "SWE",
    }
)


def read_universe(home: DataHome) -> pd.DataFrame:
    try:
        return home.read_entity("firms")
    except FileNotFoundError:
        raise SourceUnavailable(f"no firm spine at {home.entity_path('firms')} or {home.universe}") from None


@register_source
class EUOSF(Source):
    name = "eu_osf"
    provider = "OSF corporate-sustainability-tracker (osf.io), ESRS-aligned indicators 2014-2023"
    pillar = ("carbon_accounting",)
    unit_key = "firm"
    frequency = "year"
    licence = "CC-BY-4.0"
    redistribution = "open"
    outputs = ("eu_firm_crosswalk.csv", "eu_osf_esrs_indicators_long.csv", "eu_osf_esg_panel.csv")

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        raw = home.raw(self.name)
        return [download(url, raw / f, min_bytes=size, refresh=refresh) for f, (url, size) in OSF_FILES.items()]

    def crosswalk(self, home: DataHome) -> pd.DataFrame:
        uni = read_universe(home)
        if "country_iso3" in uni.columns:
            eu = uni[uni["country_iso3"].isin(EU_ISO3)].copy()
        elif "jurisdiction" in uni.columns:
            eu = uni[uni["jurisdiction"] == EU_JURISDICTION].copy()
        else:
            eu = uni.copy()
        comp = pd.read_csv(home.raw(self.name) / "osf_companies.csv")[
            ["firm", "isin", "name", "country", "primary_sics_sector"]
        ].drop_duplicates()
        comp["norm"] = comp["name"].map(norm_company_name)
        isin_lookup = {
            str(row["isin"]).strip(): row
            for row in comp.dropna(subset=["isin"]).drop_duplicates("isin").to_dict("records")
        }
        lookup = comp.drop_duplicates("norm").set_index("norm").to_dict("index")
        unit_col = "ticker" if "ticker" in eu.columns else "firm_id"
        hint_col = next((c for c in ("company_hint", "company_name", "name", unit_col) if c in eu.columns), unit_col)
        rows = []
        for _, r in eu.iterrows():
            hit = None
            if "isin" in eu.columns and pd.notna(r.get("isin")):
                hit = isin_lookup.get(str(r["isin"]).strip())
            n = norm_company_name(r[hint_col])
            if not hit:
                hit = lookup.get(n) or lookup.get(OSF_NAME_ALIASES.get(n, ""))
            if not hit:
                candidates = [k for k in lookup if len(n) >= 5 and (n in k or k in n)]
                if candidates:
                    hit = lookup[candidates[0]]
            rows.append(
                {
                    "ticker": r[unit_col],
                    "company_hint": r[hint_col],
                    "sector": r.get("sector"),
                    "osf_firm_id": hit["firm"] if hit else None,
                    "osf_name": hit["name"] if hit else None,
                    "isin": hit["isin"] if hit else r.get("isin"),
                    "country": hit["country"] if hit else r.get("country_iso3"),
                    "sics_sector": hit["primary_sics_sector"] if hit else None,
                }
            )
        return pd.DataFrame(rows)

    def build(self, home: DataHome) -> list[Path]:
        raw = home.raw(self.name)
        missing = [f for f in OSF_FILES if not (raw / f).exists()]
        if missing:
            raise SourceUnavailable(f"{self.name}: raw files {missing} not fetched")
        out_cw, out_long, out_panel = (home.processed / f for f in self.outputs)
        cw = self.crosswalk(home)
        cw.to_csv(out_cw, index=False)

        ind = pd.read_csv(raw / "osf_indicator_metadata.csv")
        target = ind[ind["discl_req"].isin(TARGET_DISCL_REQS)].copy()
        target_ids = set(target["id"])
        firm_ids = set(cw["osf_firm_id"].dropna())
        chunks = []
        for chunk in pd.read_csv(raw / "osf_esg_indicators_postprocessed.csv", chunksize=250_000, low_memory=False):
            sub = chunk[chunk["company_id"].isin(firm_ids) & chunk["data_point_id"].isin(target_ids)]
            if not sub.empty:
                chunks.append(sub)
        if not chunks:
            return [out_cw]
        long_df = pd.concat(chunks, ignore_index=True)
        long_df = long_df.merge(
            target[["id", "discl_req", "label", "label_specification", "type_standard", "refinitiv_fieldname"]],
            left_on="data_point_id", right_on="id", how="left",
        )
        long_df = long_df.merge(
            cw[["ticker", "company_hint", "osf_firm_id", "isin", "country"]].drop_duplicates("osf_firm_id"),
            left_on="company_id", right_on="osf_firm_id", how="left",
        )
        long_df.to_csv(out_long, index=False)

        labels = {k: v[0] for k, v in CORE_LABELS.items()}
        sub = long_df[long_df["label"].isin(labels) & long_df["value_final"].notna()].copy()
        sub["var"] = sub["label"].map(labels)
        sub["val_num"] = pd.to_numeric(sub["value_final"], errors="coerce")
        sub = sub.dropna(subset=["val_num"])
        idx = ["ticker", "company_hint", "isin", "country", "year"]
        panel = (
            sub.groupby([*idx, "var"], as_index=False)["val_num"].first()
            .pivot(index=idx, columns="var", values="val_num")
            .reset_index()
        )
        panel["source"] = "OSF_forsterkerstin_2026"
        panel.to_csv(out_panel, index=False)
        return [out_cw, out_long, out_panel]


def flag_scale_jumps(df: pd.DataFrame, col: str, unit_col: str = "ticker", factor: float = 100.0) -> pd.Series:
    """True where a value is at least `factor` times above or below the unit's median (unit slips)."""
    med = df.groupby(unit_col)[col].transform("median")
    ratio = df[col] / med.replace(0, np.nan)
    return (ratio >= factor) | (ratio <= 1.0 / factor)


@register_source
class EUOSFClean(Source):
    name = "eu_osf_clean"
    provider = "Derived from eu_osf"
    pillar = ("carbon_accounting",)
    unit_key = "firm"
    frequency = "year"
    licence = "CC-BY-4.0"
    redistribution = "open"
    depends_on = ("eu_osf",)
    outputs = ("eu_osf_esg_panel_clean.csv",)

    def build(self, home: DataHome) -> list[Path]:
        long_df = pd.read_csv(home.processed / "eu_osf_esrs_indicators_long.csv", low_memory=False)
        long_df["val_num"] = pd.to_numeric(long_df["value_final"], errors="coerce")
        parts = []
        for label, (var, unit) in CORE_LABELS.items():
            sub = long_df[(long_df["label"] == label) & (long_df["unit_final"] == unit) & long_df["val_num"].notna()].copy()
            sub["var"] = var
            parts.append(sub)
        filt = pd.concat(parts, ignore_index=True)
        idx = ["ticker", "company_hint", "isin", "country", "year"]
        agg = filt.groupby([*idx, "var"], as_index=False)["val_num"].median()
        panel = agg.pivot(index=idx, columns="var", values="val_num").reset_index()

        gov = long_df[(long_df["discl_req"] == "ESRS2.GOV") & (long_df["unit_final"] == "percent") & long_df["val_num"].notna()]
        if not gov.empty:
            gov_agg = gov.groupby(["ticker", "year"], as_index=False)["val_num"].max().rename(
                columns={"val_num": "gov_climate_remun_pct"}
            )
            panel = panel.merge(gov_agg, on=["ticker", "year"], how="left")
        for col in ["scope1_tco2e", "scope2_loc_tco2e", "scope2_mkt_tco2e", "scope3_tco2e", "energy_total_mwh"]:
            if col in panel.columns:
                panel[f"{col}_scale_flag"] = flag_scale_jumps(panel, col)
        out = home.processed / self.outputs[0]
        panel.to_csv(out, index=False)
        return [out]


@register_source
class EUEmissionReportsBenchmark(StagedSource):
    name = "eu_emission_reports_benchmark"
    provider = "Hugging Face dataset nopperl/corporate-emission-reports (EuroStoxx subset), compared with eu_osf_clean"
    pillar = ("carbon_accounting",)
    unit_key = "firm"
    frequency = "year"
    licence = "CC-BY-4.0"
    redistribution = "open"
    download_from = "the Hugging Face dataset nopperl/corporate-emission-reports (parquet)"
    depends_on = ("eu_osf_clean",)
    reference_files = ("hf_corp_emissions.parquet",)
    outputs = ("eu_hf_benchmark_2022.csv",)
    year = 2022

    def parse(self, home: DataHome) -> list[Path]:
        panel = pd.read_csv(home.processed / "eu_osf_esg_panel_clean.csv", low_memory=False)
        hf = pd.read_parquet(self.reference_path(home, self.reference_files[0]))
        hf_eu = hf[hf["subset"] == "eurostoxx"].copy()
        hf_eu["url_norm"] = hf_eu["url"].map(_norm_plain)
        p = panel[panel["year"] == self.year].copy()
        p["hint_norm"] = p["company_hint"].map(_norm_plain)
        rows = []
        for _, r in p.iterrows():
            hn = r["hint_norm"]
            if len(hn) < 4:
                continue
            m = hf_eu[hf_eu["url_norm"].str.contains(hn, na=False)]
            if not m.empty:
                h = m.iloc[0]
                s3_osf, s3_hf = r.get("scope3_tco2e", np.nan), h.get("scope_3", np.nan)
                rows.append(
                    {
                        "ticker": r["ticker"],
                        "company_hint": r["company_hint"],
                        "scope1_osf": r.get("scope1_tco2e", np.nan),
                        "scope1_hf": h.get("scope_1", np.nan),
                        "scope3_osf": s3_osf,
                        "scope3_hf": s3_hf,
                        "s3_osf_to_hf_ratio": (s3_osf / s3_hf) if (pd.notna(s3_osf) and pd.notna(s3_hf) and s3_hf > 0) else np.nan,
                        "hf_url": h.get("url"),
                    }
                )
        out = home.processed / self.outputs[0]
        pd.DataFrame(rows).to_csv(out, index=False)
        return [out]
