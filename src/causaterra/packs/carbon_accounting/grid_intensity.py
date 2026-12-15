"""
causaterra.packs.carbon_accounting.grid_intensity
Grid emission intensity by jurisdiction and year from the `ember_total_generation` table.

A jurisdiction is one or more Ember areas (SP10: the EU as France and Germany). For each jurisdiction and year the result has
`ember_tco2e_per_mwh`, the unweighted mean of the areas' intensities (as SP10 did), and `ember_generation_twh`, the sum of the
areas' generation. A jurisdiction or year with no rows is absent: nothing is filled in. The areas that make up a jurisdiction
are study configuration, so they are a parameter.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pandas as pd


def jurisdiction_grid_intensity(
    table: pd.DataFrame, areas: Mapping[str, Sequence[str]], *, first_year: int | None = None, last_year: int | None = None,
) -> pd.DataFrame:
    """`jurisdiction, year, ember_tco2e_per_mwh, ember_generation_twh` for the areas named, sorted by jurisdiction and year."""
    sub = table
    if first_year is not None:
        sub = sub[sub["year"] >= first_year]
    if last_year is not None:
        sub = sub[sub["year"] <= last_year]
    rows = []
    for juris, names in areas.items():
        j = sub[sub["area"].isin(list(names))]
        for yr, g in j.groupby("year"):
            rows.append({"jurisdiction": juris, "year": int(yr), "ember_tco2e_per_mwh": float(g["tco2e_per_mwh"].mean()),
                         "ember_generation_twh": float(g["generation_twh"].sum())})
    cols = ["jurisdiction", "year", "ember_tco2e_per_mwh", "ember_generation_twh"]
    return pd.DataFrame(rows, columns=cols).sort_values(["jurisdiction", "year"]).reset_index(drop=True)


__all__ = ["jurisdiction_grid_intensity"]
