"""
causaterra.packs.carbon_accounting.nger_link
Link NGER registered corporations (`au_nger_corporations`) to a universe's firms and return firm-year rows in the shape the
panel recipe reads: `nger_energy_mwh` (net energy consumed, GJ / 3.6, missing when not positive), `nger_scope1_tco2e`,
`nger_scope2_tco2e`.

Matching is by ABN when the universe has an `abn` column, else by a unique exact normalised name; a name shared by several
corporations, or by several firms, is not linked. SP10 also matched by substring (and took the first hit), which can attach a
subsidiary's or a differently named company's figures to the wrong firm; that is not done here.
When several corporations map to one firm and year, the first row is kept, as in SP10.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from causaterra.warehouse.spine import normalize_name


def link_nger_firms(corporations: pd.DataFrame, universe: pd.DataFrame, *, unit_col: str = "ticker", year_col: str = "year") -> pd.DataFrame:
    """`unit_col, year_col, nger_energy_mwh, nger_scope1_tco2e, nger_scope2_tco2e`, one row per linked firm and fiscal year."""
    uni = universe.drop_duplicates(unit_col)
    name_col = "name" if "name" in uni.columns else "company_hint"
    corp = corporations.copy()
    corp["_n"] = corp["organisation"].map(normalize_name)
    corp_names = corp.groupby("_n")["organisation"].nunique()
    unique_corp = set(corp_names[corp_names == 1].index)
    firm_name = uni.assign(_n=uni[name_col].map(normalize_name))
    firm_counts = firm_name.groupby("_n")[unit_col].nunique()
    unique_firm = set(firm_counts[firm_counts == 1].index)
    by_name = {r["_n"]: r[unit_col] for _, r in firm_name.iterrows() if r["_n"] and r["_n"] in unique_firm and r["_n"] in unique_corp}

    corp["_firm"] = corp["_n"].map(by_name)
    if "abn" in uni.columns and "abn" in corp.columns:
        abn_firm = {str(a): f for f, a in zip(uni[unit_col], uni["abn"].astype(str).str.replace(r"\D", "", regex=True), strict=True) if a}
        corp["_firm"] = corp["abn"].astype(str).map(abn_firm).combine_first(corp["_firm"])
    linked = corp[corp["_firm"].notna()]
    gj = linked["energy_gj"]
    out = pd.DataFrame({
        unit_col: linked["_firm"], year_col: linked["fiscal_year"].astype(int),
        "nger_energy_mwh": np.where(gj > 0, gj / 3.6, np.nan),
        "nger_scope1_tco2e": linked["scope1_tco2e"], "nger_scope2_tco2e": linked["scope2_tco2e"],
    })
    return out.groupby([unit_col, year_col], as_index=False).first()


__all__ = ["link_nger_firms"]
