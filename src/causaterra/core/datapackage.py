"""
causaterra.core.datapackage
The Frictionless Data Package descriptor of a public deposit's panel
(https://datapackage.org, version 2). No package-wide licence is declared, because the
columns come from sources with different licences.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import datetime as dt
from pathlib import Path
import re
from typing import Any

import pandas as pd

from causaterra.core.keys import STRING_IDENTIFIER_COLUMNS, preserve_string_identifiers

PROFILE = "https://datapackage.org/profiles/2.0/datapackage.json"
_INFERRED = {"boolean": "boolean", "integer": "integer", "floating": "number", "mixed-integer-float": "number",
             "decimal": "number", "date": "date", "datetime": "datetime"}


def _field_type(series: pd.Series) -> str:
    """The Table Schema type of a column, as pandas writes it to CSV or Parquet."""
    if isinstance(series.dtype, pd.CategoricalDtype):
        series = series.astype(series.cat.categories.dtype)
    if pd.api.types.is_bool_dtype(series):
        return "boolean"
    if pd.api.types.is_integer_dtype(series):
        return "integer"
    if pd.api.types.is_float_dtype(series):
        return "number"
    if pd.api.types.is_datetime64_any_dtype(series):
        values = series.dropna()
        # A column of midnights is written to CSV as dates only.
        only_dates = series.dt.tz is None and bool((values == values.dt.normalize()).all())
        return "date" if only_dates else "datetime"
    if pd.api.types.is_string_dtype(series) and series.dtype != object:
        return "string"
    values = series.dropna()
    if values.empty:
        return "string"
    kind = pd.api.types.infer_dtype(values, skipna=True)
    if kind == "date" and any(isinstance(v, dt.datetime) for v in values):
        return "datetime"
    return _INFERRED.get(kind, "string")


def _key_problem(frame: pd.DataFrame, keys: Sequence[str]) -> str | None:
    """Why `keys` cannot be the primary key; None when they can."""
    for key in keys:
        if key not in frame.columns:
            return f"{key} is not in the public panel"
        values = frame[key]
        if values.isna().any() or values.astype(str).str.strip().eq("").any():
            return f"{key} has missing values"
    if frame.duplicated(list(keys)).any():
        return f"{' and '.join(keys)} are not unique"
    return None


def _source_title(source: Mapping[str, Any]) -> str:
    """The attribution line of a source, as in the deposit verdict."""
    text = str(source.get("attribution") or source.get("provider") or "").strip()
    name = str(source["name"])
    return f"{name}: {text} [{source.get('licence')}]" if text else f"{name} [{source.get('licence')}]"


def data_package(
    frame: pd.DataFrame,
    *,
    file_name: str,
    unit_col: str,
    time_col: str,
    sources: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], str | None]:
    """
    The descriptor for `frame` written as `file_name`, and why it has no primary key
    (None when it has one). `sources` are the `DataMeta` records that were consumed.
    """
    parquet = Path(file_name).suffix.lower() == ".parquet"
    if parquet:
        frame = preserve_string_identifiers(frame)  # the types that are in the file
    keys = [unit_col, time_col]
    reason = _key_problem(frame, keys)

    fields = []
    for column in frame.columns:
        identifier = column == unit_col or column in STRING_IDENTIFIER_COLUMNS
        # CSV holds text, so any identifier can be declared one; Parquet keeps the stored type.
        kind = "string" if identifier and not parquet else _field_type(frame[column])
        # Parquet keeps a time span; CSV writes it as text such as "1 days".
        if parquet and pd.api.types.is_timedelta64_dtype(frame[column]):
            kind = "duration"
        entry: dict[str, Any] = {"name": str(column), "type": kind}
        if reason is None and column in keys:
            entry["constraints"] = {"required": True}
        fields.append(entry)

    schema: dict[str, Any] = {"fields": fields}
    if reason is None:
        schema["primaryKey"] = keys

    name = re.sub(r"[^a-z0-9._-]+", "-", Path(file_name).stem.lower()) or "panel"
    resource: dict[str, Any] = {"name": name, "path": file_name, "format": "parquet" if parquet else "csv"}
    if not parquet:
        resource["encoding"] = "utf-8"
    resource["schema"] = schema

    package: dict[str, Any] = {"$schema": PROFILE, "name": name, "resources": [resource]}
    if sources:
        package["sources"] = [{"title": _source_title(s)} for s in sources]
    return package, reason
