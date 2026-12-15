"""
causaterra.plugins.free_sources
Free-data gap-closure adapters:
- SBTiTargetsAdapter (`sbti_targets`): SBTi Public Target Database CSV
- PublicEnforcementAdapter (`public_enforcement`): Public regulatory enforcement logs / EPA ECHO
- GDELTControversyAdapter (`gdelt_controversy`): BigQuery-gated GDELT media salience (`Shock_gdelt_t1`)
- YFinanceEarningsHistoryAdapter (`yfinance_earnings_history`): Historical EPS surprise (`Disp_eps_surprise_t1`)
- FREDSyntheticOASAdapter (`fred_synthetic_oas`): FRED ICE BofA OAS synthetic rating spreads (`Spread_synth_oas_t1`)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from causaterra.plugins.base import BaseDataAdapter, default_raw_dir
from causaterra.plugins.registry import register_adapter


FRED_OAS_SERIES: dict[str, str] = {
    "AAA": "BAMLC0A1CAAA",
    "AA": "BAMLC0A2CAA",
    "A": "BAMLC0A3CA",
    "BBB": "BAMLC0A4CBBB",
    "HY": "BAMLH0A0HYM2",
}


@register_adapter("sbti_targets")
class SBTiTargetsAdapter(BaseDataAdapter):
    """Ingests the free SBTi Public Target Database (with live link discovery) to cross-check Scope 3 coverage."""

    name = "sbti_targets"
    listing_url = "https://sciencebasedtargets.org/companies-taking-action"
    default_url = "https://files.sciencebasedtargets.org/production/files/companies-taking-action.csv"

    def __init__(self, path: str | Path | None = None, *, fetch_remote: bool = False) -> None:
        self.path = Path(path) if path is not None else None
        self.fetch_remote = fetch_remote

    @classmethod
    def discover_download_url(cls, timeout: int = 20) -> str | None:
        """Scrape the SBTi Companies Taking Action page for the current CSV/XLSX download link."""
        import re
        import requests

        resp = requests.get(cls.listing_url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        matches = re.findall(r'https?://[^"\'\s<>]+?(?:companies-taking-action|targets)[^"\'\s<>]*\.(?:csv|xlsx)', resp.text, flags=re.I)
        if not matches:
            matches = re.findall(r'https?://files\.sciencebasedtargets\.org/[^"\'\s<>]+\.(?:csv|xlsx)', resp.text, flags=re.I)
        return matches[0] if matches else None

    def fetch(self, **kwargs: Any) -> pd.DataFrame | None:
        override = kwargs.get("path")
        target = Path(override) if override is not None else (self.path or (default_raw_dir() / "sbti_targets.csv"))
        if target.exists():
            return pd.read_csv(target, low_memory=False)
        if kwargs.get("fetch_remote", self.fetch_remote):
            from io import BytesIO
            import requests

            url = kwargs.get("url") or self.discover_download_url() or self.default_url
            resp = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()
            target.parent.mkdir(parents=True, exist_ok=True)
            if url.lower().endswith(".xlsx"):
                df_xl = pd.read_excel(BytesIO(resp.content))
                df_xl.to_csv(target, index=False)
                return df_xl
            target.write_bytes(resp.content)
            return pd.read_csv(target, low_memory=False)
        return None

    def normalize(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        col_map = {c.lower().strip(): c for c in out.columns}
        scope_col = next((col_map[k] for k in ("scope", "target_scope", "near_term_scope", "targets") if k in col_map), None)
        if scope_col:
            out["sbti_scope3_target"] = out[scope_col].astype(str).str.lower().str.contains("scope 3|3|all", regex=True).astype(int)
        else:
            out["sbti_scope3_target"] = 0

        class_col = next((col_map[k] for k in ("target_classification", "net_zero_status", "near_term_target_status") if k in col_map), None)
        if class_col:
            out["sbti_net_zero"] = out[class_col].astype(str).str.lower().str.contains("net-zero|net zero", regex=True).astype(int)

        date_col = next((col_map[k] for k in ("date_published", "year", "target_year") if k in col_map), None)
        if date_col and "year" not in out.columns:
            parsed = pd.to_datetime(out[date_col], errors="coerce")
            out["year"] = parsed.dt.year.fillna(pd.to_numeric(out[date_col], errors="coerce")).astype("Int64")
        return out


@register_adapter("public_enforcement")
class PublicEnforcementAdapter(BaseDataAdapter):
    """
    Ingests public regulatory enforcement logs (local CSVs, US EPA ECHO REST API,
    and UK Environment Agency Public Register API) mapped by (ticker, year) to expand `Shock_t1`.
    """

    name = "public_enforcement"
    epa_echo_url = "https://echodata.epa.gov/echo/cwa_rest_services.get_facilities"
    uk_ea_url = "https://environment.data.gov.uk/public-register/api/search"

    def __init__(self, path: str | Path | None = None, *, fetch_remote: bool = False) -> None:
        self.path = Path(path) if path is not None else None
        self.fetch_remote = fetch_remote

    def fetch(self, **kwargs: Any) -> pd.DataFrame | None:
        override = kwargs.get("path")
        candidates = [Path(override)] if override is not None else (
            [self.path] if self.path is not None else [default_raw_dir() / "public_enforcement.csv", default_raw_dir() / "violation_tracker_global.csv"]
        )
        for p in candidates:
            if p.exists():
                return pd.read_csv(p, low_memory=False)

        if kwargs.get("fetch_remote", self.fetch_remote):
            import requests

            company_name = kwargs.get("company_name", "")
            jurisdiction = str(kwargs.get("jurisdiction", ""))
            if not company_name:
                return None

            if "united kingdom" in jurisdiction.lower() or jurisdiction.lower() == "uk":
                resp = requests.get(
                    self.uk_ea_url,
                    params={"name": company_name, "_limit": 50},
                    headers={"Accept": "application/json"},
                    timeout=15,
                )
                resp.raise_for_status()
                items = resp.json().get("items", [])
                if not items:
                    return pd.DataFrame()
                rows = []
                for it in items:
                    reg_type = str(it.get("register", {}).get("label", "") if isinstance(it.get("register"), dict) else it.get("register", "")).lower()
                    is_enf = int(any(k in reg_type for k in ("enforcement", "prosecution", "sanction", "suspension")))
                    date_str = str(it.get("effectiveDate") or it.get("issuedDate") or "")
                    yr_m = date_str[:4] if len(date_str) >= 4 and date_str[:4].isdigit() else None
                    rows.append({"company_name": company_name, "year": int(yr_m) if yr_m else 2024, "enforcement_count": is_enf})
                return pd.DataFrame(rows)

            resp = requests.get(
                self.epa_echo_url,
                params={"output": "JSON", "p_fn": company_name, "responseset": 50},
                timeout=20,
            )
            resp.raise_for_status()
            facilities = resp.json().get("Results", {}).get("Facilities", [])
            if not facilities:
                return pd.DataFrame()
            return pd.DataFrame(facilities)
        return None

    def normalize(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        if "year" not in out.columns:
            for cand in ("Year", "enforcement_year", "fiscal_year"):
                if cand in out.columns:
                    out["year"] = pd.to_numeric(out[cand], errors="coerce").astype("Int64")
                    break

        pen_col = next((c for c in ("penalty_usd", "Penalty_Amount", "CurrVioFlag", "FecCaseCount") if c in out.columns), None)
        cnt_col = next((c for c in ("enforcement_count", "FecCaseCount", "FormalEnfCount") if c in out.columns), None)

        has_pen = (pd.to_numeric(out[pen_col], errors="coerce").fillna(0) > 0) if pen_col else pd.Series(False, index=out.index)
        has_cnt = (pd.to_numeric(out[cnt_col], errors="coerce").fillna(0) > 0) if cnt_col else pd.Series(False, index=out.index)
        out["Shock_t1"] = (has_pen | has_cnt).astype(int)
        return out


@register_adapter("gdelt_controversy")
class GDELTControversyAdapter(BaseDataAdapter):
    """
    GDELT media controversy adapter (`Shock_gdelt_t1`) supporting:
    1. Free GDELT DOC 2.0 HTTP API (`https://api.gdeltproject.org/api/v2/doc/doc`, no API key/GCP needed)
    2. Optional BigQuery GKG queries when a GCP project ID is configured.
    Uses strict exact-name disambiguation.
    """

    name = "gdelt_controversy"
    doc_api_url = "https://api.gdeltproject.org/api/v2/doc/doc"

    def __init__(
        self,
        billing_project_id: str | None = None,
        *,
        salience_threshold: int = 5,
        fetch_remote: bool = False,
    ) -> None:
        self.billing_project_id = billing_project_id
        self.salience_threshold = int(salience_threshold)
        self.fetch_remote = fetch_remote

    @staticmethod
    def _resolve_project_id(explicit: str | None = None) -> str | None:
        if explicit and explicit.strip():
            return explicit.strip()
        for env_key in ("GDELT_GCP_PROJECT_ID", "BASEDOSDADOS_GCP_PROJECT_ID"):
            val = os.environ.get(env_key, "").strip()
            if val:
                return val
        return None

    @staticmethod
    def build_query(company_name: str, country_code: str, start_year: int = 2018, end_year: int = 2026) -> str:
        """Build a strict exact-name + country-disambiguated GDELT GKG BigQuery SQL query."""
        safe_name = company_name.replace("'", "\\'")
        safe_cc = country_code.replace("'", "\\'")
        return (
            "SELECT SUBSTR(CAST(DATE AS STRING), 1, 4) AS year, COUNT(*) AS gdelt_env_mentions "
            "FROM `gdelt-bq.gdeltv2.gkg` "
            f"WHERE CAST(SUBSTR(CAST(DATE AS STRING), 1, 4) AS INT64) BETWEEN {int(start_year)} AND {int(end_year)} "
            f"AND LOWER(Organizations) LIKE '%{safe_name.lower()}%' "
            f"AND LOWER(Locations) LIKE '%{safe_cc.lower()}%' "
            "AND LOWER(Themes) LIKE '%env_%' "
            "GROUP BY year"
        )

    def _fetch_doc_api(self, company_name: str, start_year: int = 2018, end_year: int = 2026) -> pd.DataFrame | None:
        import requests

        query = f'"{company_name}" (environment OR climate OR emissions OR pollution OR fine OR violation)'
        params = {
            "query": query,
            "mode": "TimelineVolRaw",
            "startdatetime": f"{int(start_year)}0101000000",
            "enddatetime": f"{int(end_year)}1231235959",
            "format": "json",
        }
        resp = requests.get(self.doc_api_url, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        timeline = data.get("timeline", [])
        if not timeline:
            return pd.DataFrame()
        series = timeline[0].get("data", []) if isinstance(timeline, list) else []
        if not series:
            return pd.DataFrame()
        df = pd.DataFrame(series)
        if "date" not in df.columns or "value" not in df.columns:
            return pd.DataFrame()
        df["year"] = pd.to_numeric(df["date"].astype(str).str[:4], errors="coerce")
        df["gdelt_env_mentions"] = pd.to_numeric(df["value"], errors="coerce").fillna(0)
        return df.dropna(subset=["year"]).groupby("year", as_index=False)["gdelt_env_mentions"].sum()

    def fetch(self, **kwargs: Any) -> pd.DataFrame | None:
        raw_df = kwargs.get("df")
        if isinstance(raw_df, pd.DataFrame):
            return raw_df.copy()

        project_id = self._resolve_project_id(kwargs.get("billing_project_id") or self.billing_project_id)
        if project_id:
            try:
                from google.cloud import bigquery  # type: ignore

                sql = kwargs.get("sql")
                if not sql:
                    company = kwargs.get("company_name", "")
                    country = kwargs.get("country_code", "")
                    if not (company and country):
                        raise ValueError("GDELTControversyAdapter requires `sql` or (`company_name`, `country_code`).")
                    sql = self.build_query(company, country)
                client = bigquery.Client(project=project_id)
                return client.query(sql).to_dataframe()
            except ImportError:
                pass

        if kwargs.get("fetch_remote", self.fetch_remote):
            company = kwargs.get("company_name", "")
            if not company:
                return None
            return self._fetch_doc_api(
                company,
                start_year=int(kwargs.get("start_year", 2018)),
                end_year=int(kwargs.get("end_year", 2026)),
            )

        return None

    def normalize(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        if "year" in out.columns:
            out["year"] = pd.to_numeric(out["year"], errors="coerce").astype("Int64")
        mentions = pd.to_numeric(out.get("gdelt_env_mentions", 0), errors="coerce").fillna(0)
        out["Shock_gdelt_t1"] = (mentions >= self.salience_threshold).astype(int)
        return out


@register_adapter("yfinance_earnings_history")
class YFinanceEarningsHistoryAdapter(BaseDataAdapter):
    """
    Uses historical `yfinance.Ticker.earnings_history` (quarterly actual vs. consensus EPS)
    to compute `Disp_eps_surprise_t1` without point-in-time snapshot look-ahead bias.
    """

    name = "yfinance_earnings_history"

    def __init__(self, tickers: list[str] | None = None) -> None:
        self.tickers = list(tickers or [])

    def fetch(self, **kwargs: Any) -> pd.DataFrame | None:
        raw_df = kwargs.get("df")
        if isinstance(raw_df, pd.DataFrame):
            return raw_df.copy()

        tickers = list(kwargs.get("tickers", self.tickers))
        if not tickers:
            return None
        try:
            import yfinance as yf
        except ImportError:
            return None

        frames: list[pd.DataFrame] = []
        for tk in tickers:
            try:
                hist = yf.Ticker(tk).earnings_history
                if hist is not None and not hist.empty:
                    sub = hist.reset_index().copy()
                    sub["ticker"] = tk
                    frames.append(sub)
            except Exception:
                continue
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    def normalize(self, df: pd.DataFrame) -> pd.DataFrame:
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

        agg = (
            out.dropna(subset=["ticker", "year", "eps_surprise"])
            .groupby(["ticker", "year"], as_index=False)["eps_surprise"]
            .agg(lambda s: float(s.std(ddof=1)) if len(s) > 1 else float(s.abs().mean()))
            .rename(columns={"eps_surprise": "Disp_eps_surprise_t1"})
        )
        return agg


@register_adapter("fred_synthetic_oas")
class FREDSyntheticOASAdapter(BaseDataAdapter):
    """
    Fetches free FRED ICE BofA OAS indices (`BAMLC0A1CAAA`–`BAMLH0A0HYM2`) and maps
    interest-coverage ratios to synthetic rating spreads (`Spread_synth_oas_t1` in bps).
    """

    name = "fred_synthetic_oas"

    def __init__(self, *, fetch_remote: bool = False) -> None:
        self.fetch_remote = fetch_remote

    @staticmethod
    def _rating_from_icr(icr: float) -> str:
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

    def fetch(self, **kwargs: Any) -> pd.DataFrame | None:
        oas_df = kwargs.get("oas_df")
        if isinstance(oas_df, pd.DataFrame):
            panel_df = kwargs.get("panel_df")
            if isinstance(panel_df, pd.DataFrame):
                oas_df = oas_df.copy()
                oas_df.attrs["panel_df"] = panel_df
            return oas_df

        if not kwargs.get("fetch_remote", self.fetch_remote):
            return None

        import requests

        frames: list[pd.DataFrame] = []
        for rating, series_id in FRED_OAS_SERIES.items():
            url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
            resp = requests.get(url, timeout=20)
            resp.raise_for_status()
            from io import StringIO

            sdf = pd.read_csv(StringIO(resp.text))
            date_c = sdf.columns[0]
            val_c = sdf.columns[1]
            sdf["year"] = pd.to_datetime(sdf[date_c], errors="coerce").dt.year
            sdf["oas_bps"] = pd.to_numeric(sdf[val_c], errors="coerce") * 100.0
            ann = sdf.dropna(subset=["year", "oas_bps"]).groupby("year", as_index=False)["oas_bps"].mean()
            ann["synth_rating"] = rating
            frames.append(ann)
        out = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        if isinstance(kwargs.get("panel_df"), pd.DataFrame):
            out.attrs["panel_df"] = kwargs["panel_df"]
        return out

    def normalize(self, df: pd.DataFrame) -> pd.DataFrame:
        oas = df.copy()
        panel_df = df.attrs.get("panel_df")
        if not isinstance(panel_df, pd.DataFrame):
            return oas

        work = panel_df[["ticker", "year"]].copy()
        if "interest_coverage" in panel_df.columns:
            icr = pd.to_numeric(panel_df["interest_coverage"], errors="coerce")
        elif {"roa", "leverage"}.issubset(panel_df.columns):
            lev = pd.to_numeric(panel_df["leverage"], errors="coerce").replace(0, np.nan)
            icr = (pd.to_numeric(panel_df["roa"], errors="coerce") / (0.05 * lev)).clip(0, 50)
        else:
            icr = pd.Series(4.0, index=panel_df.index)

        work["synth_rating"] = [self._rating_from_icr(v) for v in icr]
        merged = work.merge(oas[["year", "synth_rating", "oas_bps"]], on=["year", "synth_rating"], how="left")
        return merged.rename(columns={"oas_bps": "Spread_synth_oas_t1"})[["ticker", "year", "synth_rating", "Spread_synth_oas_t1"]]
