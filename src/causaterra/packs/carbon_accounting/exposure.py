"""
causaterra.packs.carbon_accounting.exposure
Ex-ante carbon exposure split: firms whose pre-period physical carbon intensity
(Scope 1 + Scope 2 over their earliest reported assets) is above the cross-firm median.

Fixing the split on base years before any treatment keeps it from responding to the
treatment. Compute it before imputing emissions (e.g. carrying Scope 1 forward), so the
base-year intensity uses reported values only.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd


def ex_ante_intensity_split(
    panel: pd.DataFrame,
    *,
    base_years: Sequence[int],
    unit_col: str = "ticker",
    time_col: str = "year",
    numerator_cols: Sequence[str] = ("S1_tco2e", "S2_lb_tco2e"),
    denominator_col: str = "totalAssets",
    denominator: pd.Series | None = None,
    out_col: str = "HighPhysCarbon_ex_ante",
    intensity_col: str | None = None,
) -> pd.DataFrame:
    """
    Add `out_col`: 1 if a firm's base-year intensity is above the median across firms, else 0
    (also 0 when its intensity is undefined); NaN for firms with no base-year rows.

    Intensity = mean over `base_years` of the summed numerators (missing counted as 0)
    divided by the firm's denominator. The denominator defaults to the firm's first
    non-missing `denominator_col` in time order; pass `denominator` (indexed by unit) to
    use another. A zero denominator gives an undefined intensity.
    `intensity_col`, if given, also stores the firm's intensity on every row.
    """
    out = panel.copy()
    if denominator is None:
        ordered = out.sort_values([unit_col, time_col], kind="mergesort")
        denominator = ordered.groupby(unit_col)[denominator_col].first()

    base = out[out[time_col].isin(list(base_years))].copy()
    base["_num"] = sum(base[c].fillna(0) for c in numerator_cols)
    firm = base.groupby(unit_col, as_index=False)["_num"].mean()
    firm["_den"] = firm[unit_col].map(denominator)
    firm["_intensity"] = firm["_num"] / firm["_den"].replace(0, np.nan)
    median = firm["_intensity"].median()
    high = (firm.set_index(unit_col)["_intensity"] > median).astype(int)

    out[out_col] = out[unit_col].map(high.to_dict())
    if intensity_col:
        out[intensity_col] = out[unit_col].map(firm.set_index(unit_col)["_intensity"].to_dict())
    return out


__all__ = ["ex_ante_intensity_split"]
