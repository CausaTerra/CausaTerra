"""
causaterra.packs.carbon_accounting.scope3
Scope 3 derivations for panel assembly:

- `category_attrition_rate`: share of last year's disclosed Scope 3 categories a firm
  stopped disclosing this year (CAR).
- `physical_scope3_benchmark`: a non-monetary physical Scope 3 counterfactual
  (`S3_physical_matched`), the benchmark side of the carbon measurement wedge.
- `mean_conversion_factor`: average of matching rows in an emission-factor table
  (e.g. electricity well-to-tank plus T&D factors), used as the default energy factor.

These are plain functions, not registered metrics: they need study-supplied tables
(category disclosures, multiplier benchmarks) and run while the study builds its panel.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULT_ENERGY_FACTOR = 0.045  # tCO2e per MWh, used when no factor table or grid factor applies
DEFAULT_S3_S1_RATIO = 5.0  # used when no firm-year qualifies to estimate sector ratios


def category_attrition_rate(
    categories: pd.DataFrame,
    *,
    unit_col: str = "ticker",
    time_col: str = "reporting_year",
    category_col: str = "cat_num",
    value_col: str | None = "emissions_ghg",
    out_col: str = "CAR",
) -> pd.DataFrame:
    """
    Category Attrition Rate per unit-year from long category disclosures.

    A category is active in a year when `value_col` is positive (any listed category is
    active when `value_col` is None). CAR(t) = |active(t-1) minus active(t)| / |active(t-1)|,
    defined for unit-years with at least one active category whose previous year had one.
    Returns columns [unit_col, time_col, out_col].
    """
    if categories.empty:
        return pd.DataFrame(columns=[unit_col, time_col, out_col])

    df = categories.copy()
    if value_col is None:
        active = df
    else:
        active = df[df[value_col].notna() & (df[value_col] > 0)]
    active_sets = active.groupby([unit_col, time_col])[category_col].apply(set).to_dict()

    rows = []
    for (unit, year), current in active_sets.items():
        previous = active_sets.get((unit, year - 1))
        if previous:
            rows.append({unit_col: unit, time_col: year, out_col: len(previous - current) / len(previous)})
    return pd.DataFrame(rows, columns=[unit_col, time_col, out_col])


def mean_conversion_factor(
    factors: pd.DataFrame,
    *,
    label_col: str = "Level 1",
    pattern: str = "WTT- electricity|Transmission and distribution",
    unit_col: str = "UOM",
    unit: str = "kwh",
    value_col: str = "GHG Conversion Factor 2026",
    default: float = DEFAULT_ENERGY_FACTOR,
) -> float:
    """
    Mean of `value_col` over rows whose `label_col` matches `pattern` (case-insensitive)
    and whose `unit_col` equals `unit`; `default` when none match.

    The defaults read a UK government GHG conversion-factor table for electricity
    well-to-tank and T&D losses: kgCO2e/kWh, numerically equal to tCO2e/MWh.
    """
    rows = factors[
        factors[label_col].astype(str).str.contains(pattern, case=False, na=False)
        & (factors[unit_col].astype(str).str.lower() == unit.lower())
    ]
    values = pd.to_numeric(rows[value_col], errors="coerce").dropna()
    return float(values.mean()) if not values.empty else default


def _sector_matches(sector: object, sector_group: str, how: str) -> bool:
    if how == "token":
        # Any word longer than three letters of the benchmark's sector group appears in the sector.
        s = str(sector).lower()
        return any(w in s for w in sector_group.lower().split() if len(w) > 3)
    if how == "exact":
        return str(sector).strip().lower() == sector_group.strip().lower()
    raise ValueError(f"sector_matching must be 'token' or 'exact', got {how!r}")


def physical_scope3_benchmark(
    panel: pd.DataFrame,
    *,
    multipliers: pd.DataFrame | None = None,
    multiplier_cols: tuple[str, str, str, str] = (
        "jurisdiction",
        "sector_group",
        "upstream_multiplier",
        "energy_factor",
    ),
    multiplier_label: str = "io_multiplier",
    sector_matching: str = "token",
    energy_factor: float = DEFAULT_ENERGY_FACTOR,
    fallback_ratio: float = DEFAULT_S3_S1_RATIO,
    scope1_col: str = "S1_tco2e",
    disclosed_col: str = "S3_disclosed_matched",
    spend_share_col: str = "SpendShare_base",
    energy_col: str = "energy_total_mwh",
    grid_factor_col: str = "ember_tco2e_per_mwh",
    sector_col: str = "sector",
    jurisdiction_col: str = "jurisdiction",
    out_col: str = "S3_physical_matched",
    basis_col: str = "s3_physical_basis",
) -> pd.DataFrame:
    """
    Add a physical Scope 3 counterfactual `out_col` and its basis label `basis_col`.

    For each firm-year with Scope 1 > 0:
        S3_physical = energy_MWh x energy factor + Scope 1 x upstream multiplier
    (the energy term only when energy_MWh > 0; otherwise Scope 1 x multiplier alone).

    Upstream multiplier: the matching jurisdiction x sector row of `multipliers` (e.g.
    input-output upstream multipliers), else the sector median of disclosed S3 / S1 among
    firm-years with no spend-based share (SpendShare = 0), else the overall such median,
    else `fallback_ratio`.

    Energy factor: the multiplier row's energy factor, else the firm-year's grid factor
    (`grid_factor_col`), else `energy_factor`.

    `multiplier_cols` names the table's (jurisdiction, sector group, upstream multiplier,
    energy factor) columns. `sector_matching="token"` matches a sector group when any of
    its words longer than three letters occurs in the firm's sector, and the first such
    row in table order wins; `"exact"` requires equal names.
    """
    out = panel.copy()

    s1 = out[scope1_col]
    rep = out[(out[spend_share_col] == 0.0) & (out[disclosed_col] > 0) & (s1 > 0)]
    ratio = rep[disclosed_col] / rep[scope1_col]
    sector_ratio = ratio.groupby(rep[sector_col]).median().to_dict()
    global_ratio = float(ratio.median()) if not rep.empty else fallback_ratio

    table: dict[tuple, tuple] = {}
    if multipliers is not None:
        j_col, g_col, m_col, e_col = multiplier_cols
        for _, row in multipliers.iterrows():
            table[(row[j_col], row[g_col])] = (row[m_col], row[e_col])

    def _lookup(juris: object, sector: object) -> tuple:
        for (j, group), values in table.items():
            if j == juris and _sector_matches(sector, group, sector_matching):
                return values
        return None, None

    n = len(out)
    sectors = out[sector_col] if sector_col in out.columns else pd.Series([None] * n, index=out.index)
    juris = out[jurisdiction_col] if jurisdiction_col in out.columns else pd.Series([None] * n, index=out.index)
    pairs = pd.DataFrame({"j": juris.to_numpy(dtype=object), "s": sectors.to_numpy(dtype=object)})
    cache: dict[tuple, tuple] = {}

    def _cached(j: object, sec: object) -> tuple:
        key = (None if pd.isna(j) else j, None if pd.isna(sec) else sec)  # NaN is not a stable dict key
        if key not in cache:
            cache[key] = _lookup(j, sec)
        return cache[key]

    mwh = pd.to_numeric(out[energy_col], errors="coerce") if energy_col in out.columns else pd.Series(np.nan, index=out.index)
    grid = (
        pd.to_numeric(out[grid_factor_col], errors="coerce")
        if grid_factor_col in out.columns
        else pd.Series(np.nan, index=out.index)
    )

    values = np.full(n, np.nan)
    basis: list[object] = [None] * n
    for i, (j, sec, e, s1_i, g) in enumerate(zip(pairs["j"], pairs["s"], mwh.to_numpy(), s1.to_numpy(), grid.to_numpy())):
        io_mult, io_energy = _cached(j, sec)
        has_io = io_mult is not None and pd.notna(io_mult)
        mult = io_mult if has_io else sector_ratio.get(sec, global_ratio)
        if io_energy is not None and pd.notna(io_energy):
            e_fac = io_energy
        else:
            e_fac = g if pd.notna(g) else energy_factor
        tag = multiplier_label if has_io else "sector_physical_s3_s1"

        if pd.notna(e) and e > 0 and pd.notna(s1_i) and s1_i > 0:
            values[i] = e * e_fac + s1_i * mult
            basis[i] = f"direct_mwh_plus_{tag}"
        elif pd.notna(s1_i) and s1_i > 0:
            values[i] = s1_i * mult
            basis[i] = tag

    out[out_col] = values
    out[basis_col] = basis
    return out


__all__ = [
    "DEFAULT_ENERGY_FACTOR",
    "DEFAULT_S3_S1_RATIO",
    "category_attrition_rate",
    "mean_conversion_factor",
    "physical_scope3_benchmark",
]
