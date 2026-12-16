"""A run manifest records the command that made it and the installed dependency versions."""

from __future__ import annotations

import importlib.metadata
import json
import tomllib
from pathlib import Path

import pandas as pd
import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

import causaterra as ct
from causaterra.cli import run_study_cli

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _study(folder: Path) -> None:
    folder.mkdir(parents=True)
    rows = [
        {"ticker": f"F{i}", "year": y, "jurisdiction": f"J{i % 2}", "sector": "S",
         "Regime": 2 if (i % 2 == 0 and y >= 2022) else 0}
        for i in range(6)
        for y in range(2020, 2023)
    ]
    pd.DataFrame(rows).to_csv(folder / "panel.csv", index=False)
    (folder / "study.yaml").write_text("panel: panel.csv\nreps: 9\nanalyses:\n  - {name: coverage}\n", encoding="utf-8")


def _manifest(folder: Path) -> dict:
    return json.loads((folder / "run_manifest.json").read_text(encoding="utf-8"))


def _declared(*extras: str) -> set[str]:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    texts = list(project["dependencies"])
    for extra in extras:
        texts += project["optional-dependencies"][extra]
    return {canonicalize_name(Requirement(t).name) for t in texts}


@pytest.mark.parametrize("joined", [False, True], ids=["--opt value", "--opt=value"])
def test_the_command_is_recorded_with_portable_paths(tmp_path, monkeypatch, joined):
    study = tmp_path / "study"
    _study(study)
    monkeypatch.chdir(tmp_path)
    options = [
        ("--config", "study/study.yaml"),
        ("--panel", str(study / "panel.csv")),
        ("--out-dir", "study/results"),
        ("--reps", "19"),
        ("--format", "csv"),
    ]
    argv = [f"{k}={v}" for k, v in options] if joined else [part for pair in options for part in pair]
    assert run_study_cli([*argv, "--no-report"]) == 0

    assert _manifest(study / "results")["command"] == [
        "causaterra-run",
        "--config", "study.yaml",
        "--panel", "panel.csv",
        "--out-dir", "results",
        "--reps", "19",
        "--format", "csv",
        "--no-report",
    ]


def test_only_the_options_given_are_recorded(tmp_path):
    study = tmp_path / "study"
    _study(study)
    assert run_study_cli(["--config", str(study / "study.yaml")]) == 0
    assert _manifest(study / "outputs")["command"] == ["causaterra-run", "--config", "study.yaml"]


def test_a_run_from_python_records_no_command(tmp_path):
    study = tmp_path / "study"
    _study(study)
    spec = ct.StudySpec.from_yaml(study / "study.yaml")
    out = ct.Study(spec).run(panel_path=study / "panel.csv").export(study / "outputs")
    assert _manifest(out)["command"] == []
    assert _manifest(out)["environment"]


def test_the_environment_lists_installed_dependencies_and_nothing_else(tmp_path):
    study = tmp_path / "study"
    _study(study)
    assert run_study_cli(["--config", str(study / "study.yaml")]) == 0
    environment = _manifest(study / "outputs")["environment"]

    for name in _declared():
        assert environment[name] == importlib.metadata.version(name), name
    assert "python-dateutil" in environment  # required by pandas, not by CausaTerra itself
    assert "causaterra" not in environment
    assert not (_declared("dev") - _declared()) & set(environment)
    assert "pluggy" not in environment  # installed here, but only the test runner needs it


def test_the_dependency_walk_follows_markers_extras_and_cycles(monkeypatch):
    from causaterra.core import manifest

    requires = {
        "causaterra": ["alpha>=1", "gone", "never; python_version < '3'", "beta[fast]",
                       "plotter; extra == 'plot'", "tester; extra == 'dev'"],
        "alpha": ["causaterra", "Gamma_Lib"],
        "beta": ["speedup; extra == 'fast'", "slow; extra == 'other'"],
        "gamma-lib": ["alpha"],
    }
    installed = {"causaterra", "alpha", "beta", "plotter", "tester", "speedup", "slow", "gamma-lib", "never"}

    def version(name):
        if name not in installed:
            raise importlib.metadata.PackageNotFoundError(name)
        return f"{name}-1"

    monkeypatch.setattr(importlib.metadata, "version", version)
    monkeypatch.setattr(importlib.metadata, "requires", lambda name: requires.get(name))
    monkeypatch.setattr(manifest, "_extras", lambda name: ["dev", "plot"])
    assert manifest.dependency_versions() == {
        name: f"{name}-1" for name in ["alpha", "beta", "gamma-lib", "plotter", "speedup"]
    }
