"""
causaterra.core.units
Unit labels kept in a column beside the values: `UnitError` and conversion within a dimension.
"""

from __future__ import annotations

import pandas as pd

# Unit: (dimension, size in the dimension's smallest unit here: kgCO2e, MJ).
UNITS: dict[str, tuple[str, float]] = {
    "kgCO2e": ("mass", 1.0),
    "tCO2e": ("mass", 1_000.0),
    "ktCO2e": ("mass", 1_000_000.0),
    "kWh": ("energy", 3.6),
    "MWh": ("energy", 3_600.0),
    "GJ": ("energy", 1_000.0),
    "TJ": ("energy", 1_000_000.0),
}


class UnitError(ValueError):
    """Values in different or unknown units would be combined or converted."""


def stripped(units: pd.Series) -> pd.Series:
    """Unit labels as compared: text without surrounding space, missing when blank."""
    text = units.astype("string").str.strip()
    return text.mask(text == "")


def convert_units(df: pd.DataFrame, column: str, to: str) -> pd.DataFrame:
    """
    A copy of `df` with `column` converted to `to`, reading each row's unit from
    `<column>_unit` and writing `to` there. Rows without a value are left as they are.
    """
    unit_col = f"{column}_unit"
    if unit_col not in df.columns:
        raise UnitError(f"Cannot convert {column!r}: there is no {unit_col!r} column.")
    if to not in UNITS:
        raise UnitError(f"Cannot convert {column!r} to {to!r}; known units: {', '.join(UNITS)}.")
    values = pd.to_numeric(df[column]).astype(float)
    present = values.notna().to_numpy()
    units = stripped(df[unit_col])[present]
    if units.isna().any():
        raise UnitError(f"Cannot convert {column!r}: {int(units.isna().sum())} value(s) have no unit.")

    dimension, size = UNITS[to]
    wrong = sorted({u for u in units if u not in UNITS or UNITS[u][0] != dimension})
    if wrong:
        raise UnitError(f"Cannot convert {column!r} to {to}: it holds {', '.join(map(repr, wrong))}.")

    values.loc[present] = values[present] * units.map({u: f / size for u, (_, f) in UNITS.items()}).to_numpy(dtype=float)
    out = df.copy()
    out[column] = values
    labels = df[unit_col].astype(object)
    labels.loc[present] = to
    out[unit_col] = labels
    return out


__all__ = ["UNITS", "UnitError", "convert_units"]
