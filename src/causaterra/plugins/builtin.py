"""
causaterra.plugins.builtin
Built-in BaseDataAdapter implementations wrapping existing CSV and Base dos Dados adapters.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pandas as pd

from causaterra.plugins.base import BaseDataAdapter, default_raw_dir
from causaterra.plugins.registry import register_adapter



class _LocalCSVAdapter(BaseDataAdapter):
    """Shared base for optional licensed/academic CSV adapters in data/raw/."""

    default_filename: str = ""
    missing_message: str = ""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else None

    def fetch(self, **kwargs: Any) -> pd.DataFrame | None:
        override = kwargs.get("path")
        target = Path(override) if override is not None else (self.path or (default_raw_dir() / self.default_filename))
        if not target.exists():
            if self.missing_message:
                print(self.missing_message.format(filename=target.name))
            return None
        return pd.read_csv(target)


@register_adapter("cdp_c65")
class CDPC65Adapter(_LocalCSVAdapter):
    """CDP Climate Change C6.5 adapter with 50%/0%/100% hybrid SpendShare bounds."""

    name = "cdp_c65"
    provider = "CDP Corporate Climate Change Questionnaire (C6.5)"
    pillar = ("carbon_accounting",)
    licence = "CDP Academic / Institutional Licence"
    redistribution = "proprietary"
    default_filename = "cdp_c65.csv"
    missing_message = "[Paid/Academic Adapter] {filename} not found; SpendShare bounds need a CDP academic export."

    def normalize(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        if {"pct_spend", "pct_hybrid"}.issubset(out.columns):
            out["SpendShare_base"] = (out["pct_spend"] + 0.50 * out["pct_hybrid"]).clip(0, 1)
            out["SpendShare_lb"] = out["pct_spend"].clip(0, 1)
            out["SpendShare_ub"] = (out["pct_spend"] + out["pct_hybrid"]).clip(0, 1)
        return out


@register_adapter("wrds_financials")
class WRDSFinancialsAdapter(_LocalCSVAdapter):
    """WRDS / S&P Capital IQ / Compustat Global financials adapter."""

    name = "wrds_financials"
    provider = "WRDS / S&P Compustat Global"
    pillar = ("carbon_accounting", "climate", "greenops", "lcsa")
    licence = "WRDS / S&P Institutional Subscription"
    redistribution = "proprietary"
    default_filename = "wrds_financials.csv"
    missing_message = "[Paid Adapter] {filename} not found; no licensed financials loaded."


@register_adapter("ibes_outcomes")
class IBESOutcomesAdapter(_LocalCSVAdapter):
    """I/B/E/S analyst dispersion and implied cost of equity adapter."""

    name = "ibes_outcomes"
    provider = "Refinitiv / LSEG I/B/E/S"
    pillar = ("carbon_accounting", "climate")
    licence = "LSEG / WRDS Institutional Subscription"
    redistribution = "proprietary"
    default_filename = "ibes_outcomes.csv"
    missing_message = "[Paid Adapter] {filename} not found; analyst dispersion and implied cost of equity need an I/B/E/S export."


@register_adapter("trace_spreads")
class TRACESpreadsAdapter(_LocalCSVAdapter):
    """TRACE / Bloomberg bond OAS spread adapter."""

    name = "trace_spreads"
    provider = "FINRA TRACE / Bloomberg Fixed Income"
    pillar = ("carbon_accounting", "climate")
    licence = "FINRA / Bloomberg Institutional Subscription"
    redistribution = "proprietary"
    default_filename = "trace_spreads.csv"
    missing_message = "[Paid Adapter] {filename} not found; bond spreads need a TRACE/Bloomberg export."


@register_adapter("reprisk_shocks")
class RepRiskShocksAdapter(_LocalCSVAdapter):
    """RepRisk / RavenPack shock indicator adapter."""

    name = "reprisk_shocks"
    provider = "RepRisk ESG Risk Platform"
    pillar = ("carbon_accounting", "climate", "lcsa")
    licence = "RepRisk Institutional Subscription"
    redistribution = "proprietary"
    default_filename = "reprisk_shocks.csv"
    missing_message = "[Paid Adapter] {filename} not found; no licensed shock indicators loaded."


@register_adapter("basedosdados")
class BaseDosDadosAdapter(BaseDataAdapter):
    """Optional BigQuery adapter for Base dos Dados (Brazil/LatAm sustainability extensions)."""

    name = "basedosdados"
    provider = "Base dos Dados (Brazil public data lake)"
    pillar = ("carbon_accounting", "climate", "lcsa")
    licence = "CC-BY-4.0"
    attribution = "Base dos Dados (basedosdados.org), CC BY 4.0"
    redistribution = "open"

    def __init__(self, billing_project_id: str | None = None) -> None:
        self.billing_project_id = billing_project_id

    @staticmethod
    def _resolve_project_id(explicit: str | None = None) -> str | None:
        if explicit and explicit.strip():
            return explicit.strip()
        env_val = os.environ.get("BASEDOSDADOS_GCP_PROJECT_ID", "").strip()
        if env_val:
            return env_val
        env_path = Path.cwd() / ".env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("BASEDOSDADOS_GCP_PROJECT_ID="):
                    val = line.split("=", 1)[1].strip()
                    if val:
                        return val
        return None

    def fetch(self, **kwargs: Any) -> pd.DataFrame | None:
        sql = kwargs.get("sql")
        if not sql:
            raise ValueError("BaseDosDadosAdapter.fetch() requires a `sql` query string.")
        project_id = self._resolve_project_id(kwargs.get("billing_project_id") or self.billing_project_id)
        if not project_id:
            print("[Base dos Dados] BASEDOSDADOS_GCP_PROJECT_ID not set; skipping query.")
            return None
        try:
            import basedosdados as bd  # type: ignore
        except ImportError:
            print("[Base dos Dados] Package 'basedosdados' not installed; run with --with basedosdados.")
            return None
        return bd.read_sql(query=sql, billing_project_id=project_id)
