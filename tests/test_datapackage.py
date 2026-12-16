"""A public deposit carries a Frictionless data package descriptor that the validator accepts."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from frictionless import validate

from causaterra.warehouse import DataHome, extract_panel
from causaterra.warehouse.home import write_table_file
from test_warehouse import _universe

SOURCE = {"name": "src", "provider": "A Provider", "licence": "CC-BY-4.0", "attribution": "Cite A Provider"}


def _describe(folder: Path, frame: pd.DataFrame, suffix: str = "csv", sources=(SOURCE,)) -> tuple[Path, str | None]:
    """Write `frame` and its descriptor as an extract does; return the descriptor's path and the reason."""
    from causaterra.core.datapackage import data_package

    panel = write_table_file(frame, folder / f"panel.{suffix}")
    descriptor, reason = data_package(
        frame, file_name=panel.name, unit_col="ticker", time_col="year", sources=list(sources)
    )
    path = folder / "panel.datapackage.json"
    path.write_text(json.dumps(descriptor), encoding="utf-8")
    return path, reason


def _schema(path: Path) -> tuple[dict[str, str], dict]:
    schema = json.loads(path.read_text(encoding="utf-8"))["resources"][0]["schema"]
    return {f["name"]: f["type"] for f in schema["fields"]}, schema


def _errors(path: Path) -> list:
    report = validate(str(path))
    return [] if report.valid else report.flatten(["type", "fieldName", "note"])


def _mixed() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ticker": ["0001", "0002"],
            "year": [2019, 2019],
            "cik": [12, 34],
            "value": [1.5, np.nan],
            "count": pd.array([1, None], dtype="Int64"),
            "flag": pd.array([True, None], dtype="boolean"),
            "loose_flag": [True, None],
            "day": pd.to_datetime(["2019-01-01", "2019-12-31"]),
            "moment": pd.to_datetime(["2019-01-01 12:30:00", "2019-12-31 00:00:00"]),
            "date_object": [dt.date(2019, 1, 1), None],
            "label": pd.Categorical(["a", "b"]),
            "blank": [None, None],
        }
    )


@pytest.mark.parametrize("suffix", ["csv", "parquet"])
def test_field_types_follow_the_values_and_validate(tmp_path, suffix):
    path, reason = _describe(tmp_path, _mixed(), suffix)
    types, schema = _schema(path)
    assert reason is None
    assert types == {
        "ticker": "string", "year": "integer", "cik": "string", "value": "number", "count": "integer",
        "flag": "boolean", "loose_flag": "boolean", "day": "date", "moment": "datetime",
        "date_object": "date", "label": "string", "blank": "string",
    }
    assert schema["primaryKey"] == ["ticker", "year"]
    assert [f["name"] for f in schema["fields"] if f.get("constraints") == {"required": True}] == ["ticker", "year"]
    assert _errors(path) == []


def test_the_descriptor_names_the_file_and_the_sources(tmp_path):
    path, _ = _describe(tmp_path, _mixed(), sources=(SOURCE, {"name": "bare", "licence": "CC0"}))
    package = json.loads(path.read_text(encoding="utf-8"))
    assert package["$schema"] == "https://datapackage.org/profiles/2.0/datapackage.json"
    assert "licenses" not in package
    assert [s["title"] for s in package["sources"]] == ["src: Cite A Provider [CC-BY-4.0]", "bare [CC0]"]
    resource = package["resources"][0]
    assert (resource["path"], resource["format"]) == ("panel.csv", "csv")


def test_without_sources_the_key_is_left_out(tmp_path):
    path, _ = _describe(tmp_path, _mixed(), sources=())
    assert "sources" not in json.loads(path.read_text(encoding="utf-8"))
    assert _errors(path) == []


@pytest.mark.parametrize(
    "frame,why",
    [
        (pd.DataFrame({"ticker": ["A", "A"], "year": [2019, 2019], "v": [1, 2]}), "not unique"),
        (pd.DataFrame({"ticker": ["A", None], "year": [2019, 2020], "v": [1, 2]}), "missing values"),
        (pd.DataFrame({"ticker": ["A", " "], "year": [2019, 2020], "v": [1, 2]}), "missing values"),
        (pd.DataFrame({"ticker": ["A", "B"], "year": [2019, np.nan], "v": [1, 2]}), "missing values"),
        (pd.DataFrame({"ticker": ["A", "B"], "v": [1, 2]}), "year is not in the public panel"),
    ],
    ids=["duplicate", "null-unit", "blank-unit", "null-time", "dropped-time"],
)
def test_keys_that_cannot_identify_rows_give_no_primary_key(tmp_path, frame, why):
    path, reason = _describe(tmp_path, frame)
    assert why in reason
    assert "primaryKey" not in _schema(path)[1]
    assert not any("constraints" in f for f in _schema(path)[1]["fields"])


def _study(tmp_path: Path) -> tuple[DataHome, Path]:
    """A data home with an open and a fetch-only source, and a study that reads both."""
    from test_step5_v010 import _seed_minimal_home

    home = DataHome(tmp_path / "home")
    _seed_minimal_home(home)
    pd.DataFrame({"ticker": ["A"], "year": [2019], "Disp_eps_surprise_t1": [0.12]}).to_parquet(
        home.processed / "yfinance_earnings_history.parquet", index=False
    )
    study = tmp_path / "study"
    study.mkdir()
    _universe(study / "universe.csv")
    return home, study


def _extract(home: DataHome, study: Path, suffix: str, **extra) -> Path:
    settings = {
        "universe": "universe.csv",
        "ex_ante_base_years": [2018],
        "overlays": [{"file": "yfinance_earnings_history.parquet"}],
        "columns": ["ticker", "year", "S1_tco2e", "Disp_eps_surprise_t1"],
        "out": f"panel.{suffix}",
        **extra,
    }
    return extract_panel(settings, study_dir=study, home=home, public_deposit=True)


@pytest.mark.parametrize("suffix", ["csv", "parquet"])
def test_a_public_deposit_validates_and_omits_redacted_columns(tmp_path, suffix):
    home, study = _study(tmp_path)
    _extract(home, study, suffix)
    path = study / "panel_public.datapackage.json"
    types, schema = _schema(path)
    assert list(types) == ["ticker", "year", "S1_tco2e"]
    assert types["ticker"] == "string" and schema["primaryKey"] == ["ticker", "year"]
    assert json.loads(path.read_text(encoding="utf-8"))["sources"]
    assert _errors(path) == []
    provenance = json.loads((study / f"panel.{suffix}.provenance.json").read_text(encoding="utf-8"))
    assert provenance["public_deposit"]["datapackage"] == path.name


def test_a_value_of_the_wrong_type_fails_validation(tmp_path):
    home, study = _study(tmp_path)
    _extract(home, study, "csv")
    public = study / "panel_public.csv"
    frame = pd.read_csv(public, dtype=str)
    frame.loc[0, "S1_tco2e"] = "twelve"
    frame.to_csv(public, index=False)
    assert any(e[0] == "type-error" and e[1] == "S1_tco2e" for e in _errors(study / "panel_public.datapackage.json"))


def test_the_extract_says_why_there_is_no_primary_key(tmp_path, capsys):
    home, study = _study(tmp_path)
    _extract(home, study, "csv", columns=["ticker", "S1_tco2e"])
    assert "no primary key: year is not in the public panel" in capsys.readouterr().out
    assert "primaryKey" not in _schema(study / "panel_public.datapackage.json")[1]


def test_no_descriptor_without_a_public_deposit(tmp_path):
    home, study = _study(tmp_path)
    extract_panel(
        {"universe": "universe.csv", "ex_ante_base_years": [2018], "out": "panel.csv"}, study_dir=study, home=home
    )
    assert not list(study.glob("*datapackage*"))


@pytest.mark.parametrize("suffix", ["csv", "parquet"])
def test_a_timedelta_column_validates(tmp_path, suffix):
    frame = pd.DataFrame(
        {"ticker": ["A", "B"], "year": [2019, 2019], "lag": pd.to_timedelta(["1 day", "2 days 03:00:00"])}
    )
    path, _ = _describe(tmp_path, frame, suffix)
    assert _errors(path) == []
    assert _schema(path)[0]["lag"] == ("duration" if suffix == "parquet" else "string")
