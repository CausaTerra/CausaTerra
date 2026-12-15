"""
causaterra.packs.carbon_accounting.metrics
Carbon-accounting metrics: the carbon measurement wedge (CMW, Delta_S3) and ln_Assets,
registered separately so a study computes only what it uses.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from causaterra.core.metrics import register_metric
from causaterra.econometrics import winsorize_series


@register_metric(
    "carbon_measurement_wedge",
    pillar="carbon_accounting",
    requires=("S3_disclosed_matched", "S3_physical_matched", "Assets_t_minus_1"),
    produces=("CMW", "Delta_S3"),
    unit_key="firm",
    frequency="year",
    # Not ordered: positive = disclosed below the physical benchmark, negative = above.
    direction=0,
    units={"CMW": "log ratio", "Delta_S3": "tCO2e per unit of lagged assets"},
    measurement_basis="hybrid",
    description=(
        "Boundary-matched Carbon Measurement Wedge CMW = ln(S3_physical / S3_disclosed) for "
        "positive disclosers and unlogged Delta_S3 = (S3_physical - S3_disclosed) / Assets_t-1; "
        "both winsorised at 1/99%."
    ),
)
def compute_measurement_wedge(df: pd.DataFrame) -> pd.DataFrame:
    """Compute boundary-matched CMW (positive disclosers) and unlogged Delta_S3 (full panel)."""
    out = df.copy()
    pos_mask = (out["S3_disclosed_matched"] > 0) & (out["S3_physical_matched"] > 0)
    out["CMW"] = np.nan
    out.loc[pos_mask, "CMW"] = np.log(
        out.loc[pos_mask, "S3_physical_matched"] / out.loc[pos_mask, "S3_disclosed_matched"]
    )
    out["CMW"] = winsorize_series(out["CMW"])

    delta_mask = (
        out["S3_physical_matched"].notna()
        & out["S3_disclosed_matched"].notna()
        & (out["Assets_t_minus_1"] > 0)
    )
    out["Delta_S3"] = np.nan
    out.loc[delta_mask, "Delta_S3"] = (
        out.loc[delta_mask, "S3_physical_matched"] - out.loc[delta_mask, "S3_disclosed_matched"]
    ) / out.loc[delta_mask, "Assets_t_minus_1"]
    out["Delta_S3"] = winsorize_series(out["Delta_S3"])
    return out


@register_metric(
    "ln_assets",
    pillar="carbon_accounting",
    requires=("totalAssets",),
    produces=("ln_Assets",),
    unit_key="firm",
    frequency="year",
    direction=0,
    units={"ln_Assets": "log currency"},
    measurement_basis="financial",
    description="Firm size control ln(totalAssets); NaN where totalAssets <= 0.",
)
def compute_ln_assets(df: pd.DataFrame) -> pd.DataFrame:
    """Standardize the firm-size control ln_Assets from totalAssets."""
    out = df.copy()
    out["ln_Assets"] = np.where(out["totalAssets"] > 0, np.log(out["totalAssets"]), np.nan)
    return out


def compute_cmw(df: pd.DataFrame) -> pd.DataFrame:
    """
    Convenience wrapper: CMW and Delta_S3, then ln_Assets when totalAssets is present.
    """
    out = compute_measurement_wedge(df)
    if "totalAssets" in out.columns:
        out = compute_ln_assets(out)
    return out
