"""
causaterra.packs.carbon_accounting.sources.free_gap
Warehouse `Source` implementations for the five free gap-closure datasets (migrated from
`causaterra.plugins.free_sources` so all free/public ingestion lives under `$CAUSATERRA_HOME`
with `DataMeta` licence tracking):

- `sbti_targets` (`tier="bulk"`, `redistribution="fetch_only"`): SBTi Public Target Dashboard
- `fred_synthetic_oas` (`tier="bulk"`, `redistribution="fetch_only"`): FRED ICE BofA OAS series
- `public_enforcement` (`tier="scoped"`, `redistribution="open"`): US EPA ECHO & UK EA registers
- `gdelt_controversy` (`tier="scoped"`, `redistribution="open"`): GDELT DOC 2.0 / BigQuery GKG
- `yfinance_earnings_history` (`tier="scoped"`, `redistribution="fetch_only"`): Historical EPS surprise
"""

from __future__ import annotations

from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import re

import numpy as np
import pandas as pd

from causaterra.warehouse.home import DataHome, read_table_file, write_table_file
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source

FRED_OAS_SERIES: dict[str, str] = {
    "AAA": "BAMLC0A1CAAA",
    "AA": "BAMLC0A2CAA",
    "A": "BAMLC0A3CA",
    "BBB": "BAMLC0A4CBBB",
    "HY": "BAMLH0A0HYM2",
}


def normalize_sbti_targets(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    col_map = {c.lower().strip(): c for c in out.columns}
    scope_col = next((col_map[k] for k in ("scope", "target_scope", "near_term_scope", "targets") if k in col_map), None)
    if scope_col:
        out["sbti_scope3_target"] = (
            out[scope_col].astype(str).str.lower().str.contains("scope 3|3|all", regex=True).astype(int)
        )
    else:
        out["sbti_scope3_target"] = 0

    class_col = next(
        (col_map[k] for k in ("target_classification", "net_zero_status", "near_term_target_status") if k in col_map),
        None,
    )
    if class_col:
        out["sbti_net_zero"] = (
            out[class_col].astype(str).str.lower().str.contains("net-zero|net zero", regex=True).astype(int)
        )

    date_col = next((col_map[k] for k in ("date_published", "year", "target_year") if k in col_map), None)
    if date_col and "year" not in out.columns:
        parsed = pd.to_datetime(out[date_col], errors="coerce")
        out["year"] = parsed.dt.year.fillna(pd.to_numeric(out[date_col], errors="coerce")).astype("Int64")
    return out


def normalize_public_enforcement(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "year" not in out.columns:
        for cand in ("Year", "enforcement_year", "fiscal_year"):
            if cand in out.columns:
                out["year"] = pd.to_numeric(out[cand], errors="coerce").astype("Int64")
                break

    pen_col = next(
        (c for c in ("penalty_usd", "Penalty_Amount", "CurrVioFlag", "FecCaseCount") if c in out.columns), None
    )
    cnt_col = next((c for c in ("enforcement_count", "FecCaseCount", "FormalEnfCount") if c in out.columns), None)

    has_pen = (
        (pd.to_numeric(out[pen_col], errors="coerce").fillna(0) > 0)
        if pen_col
        else pd.Series(False, index=out.index)
    )
    has_cnt = (
        (pd.to_numeric(out[cnt_col], errors="coerce").fillna(0) > 0)
        if cnt_col
        else pd.Series(False, index=out.index)
    )
    out["Shock_t1"] = (has_pen | has_cnt).astype(int)
    return out


def normalize_gdelt_controversy(df: pd.DataFrame, *, salience_threshold: int = 5) -> pd.DataFrame:
    out = df.copy()
    if "year" in out.columns:
        out["year"] = pd.to_numeric(out["year"], errors="coerce").astype("Int64")
    mentions = pd.to_numeric(out.get("gdelt_env_mentions", 0), errors="coerce").fillna(0)
    out["Shock_gdelt_t1"] = (mentions >= int(salience_threshold)).astype(int)
    return out


def normalize_yfinance_earnings(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if out.empty:
        return out
    date_col = next((c for c in ("quarter", "index", "date", "period_end") if c in out.columns), None)
    if date_col and "year" not in out.columns:
        out["year"] = pd.to_datetime(out[date_col], errors="coerce").dt.year

    eps_act = pd.to_numeric(out["epsActual"], errors="coerce")
    eps_est = pd.to_numeric(out["epsEstimate"], errors="coerce")
    denom = np.maximum(eps_est.abs(), 0.01)
    out["eps_surprise"] = (eps_act - eps_est) / denom

    return (
        out.dropna(subset=["ticker", "year", "eps_surprise"])
        .groupby(["ticker", "year"], as_index=False)["eps_surprise"]
        .agg(lambda s: float(s.std(ddof=1)) if len(s) > 1 else float(s.abs().mean()))
        .rename(columns={"eps_surprise": "Disp_eps_surprise_t1"})
    )


def rating_from_icr(icr: float) -> str:
    if pd.isna(icr):
        return "BBB"
    if icr >= 12.5:
        return "AAA"
    if icr >= 8.5:
        return "AA"
    if icr >= 5.5:
        return "A"
    if icr >= 3.0:
        return "BBB"
    return "HY"


@register_source
class SBTiTargetsSource(Source):
    name = "sbti_targets"
    provider = "Science Based Targets initiative (SBTi) Public Target Dashboard"
    pillar = ("carbon_accounting", "climate")
    unit_key = "firm"
    frequency = "year"
    licence = "SBTi Website Terms of Use"
    attribution = "Science Based Targets initiative (sciencebasedtargets.org)"
    redistribution = "fetch_only"
    tier = "bulk"
    outputs = ("sbti_targets.parquet",)

    listing_url = "https://sciencebasedtargets.org/companies-taking-action"
    default_url = "https://files.sciencebasedtargets.org/production/files/companies-taking-action.csv"

    @classmethod
    def discover_download_url(cls, timeout: int = 20) -> str | None:
        import requests

        resp = requests.get(cls.listing_url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        matches = re.findall(
            r'https?://[^"\'\s<>]+?(?:companies-taking-action|targets)[^"\'\s<>]*\.(?:csv|xlsx)',
            resp.text,
            flags=re.I,
        )
        if not matches:
            matches = re.findall(
                r'https?://files\.sciencebasedtargets\.org/[^"\'\s<>]+\.(?:csv|xlsx)', resp.text, flags=re.I
            )
        return matches[0] if matches else None

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        import requests

        raw_dir = home.raw(self.name)
        target = raw_dir / "sbti_targets.csv"
        if target.exists() and not refresh:
            return [target]
        url = self.discover_download_url() or self.default_url
        resp = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        if url.lower().endswith(".xlsx"):
            pd.read_excel(BytesIO(resp.content)).to_csv(target, index=False)
        else:
            target.write_bytes(resp.content)
        return [target]

    def build(self, home: DataHome) -> list[Path]:
        raw_csv = home.raw(self.name) / "sbti_targets.csv"
        if not raw_csv.exists():
            raise SourceUnavailable(f"{self.name}: raw file {raw_csv.name} not fetched")
        norm = normalize_sbti_targets(read_table_file(raw_csv))
        out = home.processed / self.outputs[0]
        write_table_file(norm, out)
        return [out]


@register_source
class FREDSyntheticOASSource(Source):
    name = "fred_synthetic_oas"
    provider = "FRED ICE BofA Corporate Option-Adjusted Spread Indices (BAMLC0A1CAAA–BAMLH0A0HYM2)"
    pillar = ("carbon_accounting", "climate")
    unit_key = "sector"
    frequency = "year"
    licence = "FRED / ICE Data Indices Terms of Use"
    attribution = "ICE Data Indices, LLC, retrieved from FRED, Federal Reserve Bank of St. Louis"
    redistribution = "fetch_only"
    tier = "bulk"
    outputs = ("fred_oas_annual.parquet",)

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        import requests

        raw_dir = home.raw(self.name)
        written: list[Path] = []
        for rating, series_id in FRED_OAS_SERIES.items():
            dest = raw_dir / f"{rating}_{series_id}.csv"
            if dest.exists() and not refresh:
                written.append(dest)
                continue
            url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
            resp = requests.get(url, timeout=20)
            resp.raise_for_status()
            dest.write_text(resp.text, encoding="utf-8")
            written.append(dest)
        return written

    def build(self, home: DataHome) -> list[Path]:
        raw_dir = home.raw(self.name)
        frames: list[pd.DataFrame] = []
        for rating, series_id in FRED_OAS_SERIES.items():
            src_csv = raw_dir / f"{rating}_{series_id}.csv"
            if not src_csv.exists():
                continue
            sdf = pd.read_csv(src_csv)
            sdf["year"] = pd.to_datetime(sdf[sdf.columns[0]], errors="coerce").dt.year
            sdf["oas_bps"] = pd.to_numeric(sdf[sdf.columns[1]], errors="coerce") * 100.0
            ann = sdf.dropna(subset=["year", "oas_bps"]).groupby("year", as_index=False)["oas_bps"].mean()
            ann["year"] = ann["year"].astype(int)
            ann["synth_rating"] = rating
            frames.append(ann)
        if not frames:
            raise SourceUnavailable(f"{self.name}: no raw FRED OAS files in {raw_dir}")
        out = home.processed / self.outputs[0]
        write_table_file(pd.concat(frames, ignore_index=True), out)
        return [out]


@register_source
class PublicEnforcementSource(Source):
    name = "public_enforcement"
    provider = "US EPA ECHO & UK Environment Agency Public Enforcement Registers"
    pillar = ("carbon_accounting", "climate")
    unit_key = "firm"
    frequency = "year"
    licence = "US Public Domain / UK Open Government Licence v3.0"
    attribution = "US EPA ECHO (echo.epa.gov) and UK Environment Agency Public Register (OGL v3.0)"
    redistribution = "open"
    tier = "scoped"
    outputs = ("public_enforcement.parquet",)

    epa_echo_url = "https://echodata.epa.gov/echo/cwa_rest_services.get_facilities"
    uk_ea_url = "https://environment.data.gov.uk/public-register/api/search"

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        import requests

        uni = self.target_universe(home)
        if uni is None or uni.empty:
            raise SourceUnavailable(f"{self.name}: pass --universe with target firms")
        raw_dir = home.raw(self.name)
        dest = raw_dir / "public_enforcement_raw.csv"
        if dest.exists() and not refresh:
            return [dest]

        name_col = next((c for c in ("company_hint", "company_name", "name", "ticker") if c in uni.columns), None)
        unit_col = next((c for c in ("ticker", "firm_id") if c in uni.columns), name_col)
        jur_col = next((c for c in ("country_iso3", "jurisdiction", "country") if c in uni.columns), None)
        if not name_col or not unit_col:
            raise SourceUnavailable(f"{self.name}: universe requires a company name and unit identifier column")

        rows: list[dict] = []
        for _, r in uni.iterrows():
            cname = str(r[name_col]).strip()
            uid = str(r[unit_col]).strip()
            jur = str(r[jur_col]).lower() if jur_col and pd.notna(r[jur_col]) else ""
            if not cname:
                continue
            try:
                if jur in ("gbr", "uk", "united kingdom"):
                    resp = requests.get(
                        self.uk_ea_url,
                        params={"name": cname, "_limit": 50},
                        headers={"Accept": "application/json"},
                        timeout=15,
                    )
                    resp.raise_for_status()
                    for it in resp.json().get("items", []):
                        reg_type = str(
                            it.get("register", {}).get("label", "")
                            if isinstance(it.get("register"), dict)
                            else it.get("register", "")
                        ).lower()
                        is_enf = int(any(k in reg_type for k in ("enforcement", "prosecution", "sanction", "suspension")))
                        date_str = str(it.get("effectiveDate") or it.get("issuedDate") or "")
                        yr = int(date_str[:4]) if len(date_str) >= 4 and date_str[:4].isdigit() else 2024
                        rows.append({"ticker": uid, "company_name": cname, "year": yr, "enforcement_count": is_enf})
                else:
                    resp = requests.get(
                        self.epa_echo_url,
                        params={"output": "JSON", "p_fn": cname, "responseset": 50},
                        timeout=20,
                    )
                    resp.raise_for_status()
                    for fac in resp.json().get("Results", {}).get("Facilities", []) or []:
                        rows.append({"ticker": uid, "company_name": cname, "year": 2024, **fac})
            except Exception:
                continue
        pd.DataFrame(rows).to_csv(dest, index=False)
        return [dest]

    def build(self, home: DataHome) -> list[Path]:
        raw_dir = home.raw(self.name)
        candidates = [raw_dir / "public_enforcement_raw.csv", raw_dir / "public_enforcement.csv"]
        src_file = next((p for p in candidates if p.exists()), None)
        if src_file is None:
            raise SourceUnavailable(f"{self.name}: no raw enforcement file in {raw_dir}")
        df = read_table_file(src_file)
        norm = normalize_public_enforcement(df) if not df.empty else pd.DataFrame(columns=["ticker", "year", "Shock_t1"])
        out = home.processed / self.outputs[0]
        write_table_file(norm, out)
        return [out]


@register_source
class GDELTControversySource(Source):
    name = "gdelt_controversy"
    provider = "GDELT Project DOC 2.0 / Global Knowledge Graph"
    pillar = ("carbon_accounting", "climate")
    unit_key = "firm"
    frequency = "year"
    licence = "GDELT Project Open Data Terms"
    attribution = "The GDELT Project (gdeltproject.org)"
    redistribution = "open"
    tier = "scoped"
    outputs = ("gdelt_controversy.parquet",)
    salience_threshold: int = 5
    doc_api_url = "https://api.gdeltproject.org/api/v2/doc/doc"

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        import requests

        uni = self.target_universe(home)
        if uni is None or uni.empty:
            raise SourceUnavailable(f"{self.name}: pass --universe with target firms")
        raw_dir = home.raw(self.name)
        dest = raw_dir / "gdelt_mentions.csv"
        if dest.exists() and not refresh:
            return [dest]

        name_col = next((c for c in ("company_hint", "company_name", "name", "ticker") if c in uni.columns), None)
        unit_col = next((c for c in ("ticker", "firm_id") if c in uni.columns), name_col)
        if not name_col or not unit_col:
            raise SourceUnavailable(f"{self.name}: universe requires company name and unit identifier columns")

        frames: list[pd.DataFrame] = []
        for _, r in uni.iterrows():
            cname = str(r[name_col]).strip()
            uid = str(r[unit_col]).strip()
            if not cname:
                continue
            try:
                resp = requests.get(
                    self.doc_api_url,
                    params={
                        "query": f'"{cname}" (environment OR climate OR emissions OR pollution OR fine OR violation)',
                        "mode": "TimelineVolRaw",
                        "startdatetime": "20180101000000",
                        "enddatetime": "20261231235959",
                        "format": "json",
                    },
                    timeout=15,
                )
                resp.raise_for_status()
                timeline = resp.json().get("timeline", [])
                series = timeline[0].get("data", []) if timeline and isinstance(timeline, list) else []
                if series:
                    sdf = pd.DataFrame(series)
                    sdf["year"] = pd.to_numeric(sdf["date"].astype(str).str[:4], errors="coerce")
                    sdf["gdelt_env_mentions"] = pd.to_numeric(sdf["value"], errors="coerce").fillna(0)
                    ann = sdf.dropna(subset=["year"]).groupby("year", as_index=False)["gdelt_env_mentions"].sum()
                    ann["ticker"] = uid
                    frames.append(ann)
            except Exception:
                continue
        out_df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["ticker", "year", "gdelt_env_mentions"])
        out_df.to_csv(dest, index=False)
        return [dest]

    def build(self, home: DataHome) -> list[Path]:
        raw_csv = home.raw(self.name) / "gdelt_mentions.csv"
        if not raw_csv.exists():
            raise SourceUnavailable(f"{self.name}: raw file {raw_csv.name} not fetched")
        df = read_table_file(raw_csv)
        norm = normalize_gdelt_controversy(df, salience_threshold=self.salience_threshold)
        out = home.processed / self.outputs[0]
        write_table_file(norm, out)
        return [out]


@register_source
class YFinanceEarningsHistorySource(Source):
    name = "yfinance_earnings_history"
    provider = "Yahoo Finance quarterly actual vs. consensus EPS history (via yfinance)"
    pillar = ("carbon_accounting", "climate")
    unit_key = "firm"
    frequency = "year"
    licence = "Yahoo Finance Terms of Service"
    attribution = "Yahoo Finance (finance.yahoo.com)"
    redistribution = "fetch_only"
    tier = "scoped"
    outputs = ("yfinance_earnings_history.parquet",)

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        uni = self.target_universe(home)
        if uni is None or uni.empty or "ticker" not in uni.columns:
            raise SourceUnavailable(f"{self.name}: pass --universe with a `ticker` column")
        raw_dir = home.raw(self.name)
        dest = raw_dir / "earnings_history.csv"
        if dest.exists() and not refresh:
            return [dest]
        try:
            import yfinance as yf
        except ImportError as exc:
            raise SourceUnavailable(f"{self.name}: yfinance is not installed") from exc

        frames: list[pd.DataFrame] = []
        for tk in uni["ticker"].dropna().astype(str).unique():
            try:
                hist = yf.Ticker(tk).earnings_history
                if hist is not None and not hist.empty:
                    sub = hist.reset_index().copy()
                    sub["ticker"] = tk
                    frames.append(sub)
            except Exception:
                continue
        out_df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["ticker", "quarter", "epsActual", "epsEstimate"])
        out_df.to_csv(dest, index=False)
        return [dest]

    def build(self, home: DataHome) -> list[Path]:
        raw_csv = home.raw(self.name) / "earnings_history.csv"
        if not raw_csv.exists():
            raise SourceUnavailable(f"{self.name}: raw file {raw_csv.name} not fetched")
        df = read_table_file(raw_csv)
        norm = normalize_yfinance_earnings(df)
        out = home.processed / self.outputs[0]
        write_table_file(norm, out)
        return [out]


__all__ = [
    "FRED_OAS_SERIES",
    "FREDSyntheticOASSource",
    "GDELTControversySource",
    "PublicEnforcementSource",
    "SBTiTargetsSource",
    "YFinanceEarningsHistorySource",
    "normalize_gdelt_controversy",
    "normalize_public_enforcement",
    "normalize_sbti_targets",
    "normalize_yfinance_earnings",
    "rating_from_icr",
]
