"""Unit guard and data package probes. Run with the repository's venv; argument: an empty folder."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import causaterra as ct
from causaterra.core.datapackage import data_package

out = Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=True)
print("pandas", pd.__version__)


def roll(df, groups, **kw):
    try:
        result, _ = ct.rollup_panel(df, group_cols=groups, rules=[ct.RollupRule("total", "sum", value_col="v")], **kw)
        print(result.to_string(index=False))
    except Exception as exc:
        print(type(exc).__name__, exc)


df = pd.DataFrame({
    "firm": pd.Categorical(["a", "a", "b"]), "year": pd.Categorical([2020, 2020, 2021]),
    "v": [1.0, 2.0, 4.0], "v_unit": ["EUR", "EUR", "USD"],
})
print("\n-- two categorical group columns, this pandas' default")
roll(df, ["firm", "year"])

original = pd.DataFrame.groupby


def observed_false(self, *args, **kwargs):
    kwargs.setdefault("observed", False)
    return original(self, *args, **kwargs)


print("\n-- same with observed=False (the pandas 2.2 default, simulated)")
pd.DataFrame.groupby = observed_false
try:
    roll(df, ["firm", "year"])
finally:
    pd.DataFrame.groupby = original

print("\n-- rule output named like a group column's unit / other collisions")
roll(pd.DataFrame({"total_unit": ["p", "p"], "v": [1.0, 2.0], "v_unit": ["EUR", "EUR"]}), ["total_unit"])

print("\n-- long format with a column called `unit` (no <column>_unit)")
roll(pd.DataFrame({"firm": ["a", "a"], "v": [1.0, 1000.0], "unit": ["tCO2e", "kgCO2e"]}), ["firm"])

print("\n-- data package against the Frictionless validator")
from frictionless import Package  # noqa: E402

cases = {
    "datetime_not_midnight": pd.to_datetime(["2020-01-01 12:30:00", "2020-02-01 00:00:00"]),
    "datetime_tz": pd.to_datetime(["2020-01-01 12:30:00", "2020-02-01 00:00:00"]).tz_localize("UTC"),
    "datetime_fraction": pd.to_datetime(["2020-01-01 12:30:00.500", "2020-02-01 00:00:00"], format="ISO8601"),
    "date_midnight": pd.to_datetime(["2020-01-01", "2020-02-01"]),
    "infinite_float": [np.inf, -np.inf],
    "bool_with_missing": pd.Series([True, None], dtype=object),
    "nullable_bool": pd.array([True, None], dtype="boolean"),
    "nullable_int": pd.array([1, None], dtype="Int64"),
    "timedelta": pd.to_timedelta(["1 day", "2 days"]),
    "all_missing": [np.nan, np.nan],
    "mixed_objects": pd.Series([1, "a"], dtype=object),
}
for name, values in cases.items():
    for suffix in (".csv", ".parquet"):
        frame = pd.DataFrame({"ticker": ["F1", "F2"], "year": [2020, 2021]})
        frame[name] = values
        path = out / f"{name}{suffix}"
        try:
            if suffix == ".csv":
                frame.to_csv(path, index=False)
            else:
                frame.to_parquet(path, index=False)
        except Exception as exc:
            print(f"{name}{suffix}: not written ({type(exc).__name__})")
            continue
        descriptor, _ = data_package(frame, file_name=path.name, unit_col="ticker", time_col="year", sources=[])
        dpath = out / f"{name}{suffix}.datapackage.json"
        dpath.write_text(json.dumps(descriptor), encoding="utf-8")
        report = Package(str(dpath)).validate()
        kind = descriptor["resources"][0]["schema"]["fields"][2]["type"]
        notes = [] if report.valid else report.flatten(["type", "note"])[:2]
        print(f"{name}{suffix}: declared {kind}, valid={report.valid} {notes}")

print("\n-- R1: wrong currency on the wrong firm-year (observed=False, simulated)")
pd.DataFrame.groupby = observed_false
try:
    roll(pd.DataFrame({"firm": pd.Categorical(["a", "b"]), "year": pd.Categorical([2021, 2020]),
                       "v": [1.0, 4.0], "v_unit": ["EUR", "USD"]}), ["firm", "year"])
finally:
    pd.DataFrame.groupby = original
