"""
No file written by an extract or a run names the study folder, the data home or the home
directory.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pandas as pd
import pytest

from causaterra.cli import extract_cli, run_study_cli
from causaterra.warehouse import DataHome, extract_panel
from test_warehouse import _universe, _write_processed

WINDOWS = os.name == "nt"
RULES_CSV = "jurisdiction,cohort_contains,start,end,regime\nX,2019,2019,,2\n"


def _forms(folder: Path) -> list[str]:
    plain = str(folder)
    return list(dict.fromkeys([plain, folder.as_posix(), plain.replace("\\", "\\\\")]))


def _fold(text: str) -> str:
    return text.lower() if WINDOWS else text


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def scan(files: list[Path], folders: list[Path]) -> list[str]:
    """`<file>: <form>` for every local folder found in any of `files`."""
    found = []
    for path in files:
        if path.suffix == ".json":
            texts = list(_strings(json.loads(path.read_text(encoding="utf-8"))))
        elif path.suffix == ".parquet":
            frame = pd.read_parquet(path)
            texts = [str(c) for c in frame.columns] + [str(v) for c in frame.columns for v in frame[c].tolist()]
        else:
            texts = [path.read_bytes().decode("utf-8", errors="surrogateescape")]
        haystack = _fold("\n".join(texts))
        for folder in folders:
            found += [f"{path.name}: {form}" for form in _forms(folder) if _fold(form) in haystack]
    return found


@pytest.fixture
def local(tmp_path, monkeypatch):
    """A data home with processed files, and a study folder beside it."""
    home = DataHome(tmp_path / "datahome")
    _write_processed(home.processed)
    monkeypatch.setenv("CAUSATERRA_HOME", str(home.root))
    study = tmp_path / "study"
    (study / "data").mkdir(parents=True)
    _universe(study / "data" / "universe.csv")
    (study / "data" / "rules.csv").write_text(RULES_CSV, encoding="utf-8")
    return home, study


@pytest.mark.parametrize("suffix", ["csv", "parquet"])
def test_no_written_file_names_a_local_folder(local, suffix):
    home, study = local
    pd.DataFrame({"ticker": ["A"], "year": [2019], "note": ["study-only"]}).to_csv(
        study / "data" / "own.csv", index=False
    )
    # Absolute paths in the config, inside the study folder and inside the data home.
    (study / "study.yaml").write_text(
        "extract:\n"
        f"  universe: '{(study / 'data' / 'universe.csv').as_posix()}'\n"
        "  regime_rules: data/rules.csv\n"
        "  ex_ante_base_years: [2018]\n"
        "  overlays:\n"
        f"    - {{file: '{(home.processed / 'shocks.csv').as_posix()}'}}\n"
        "    - {file: data/own.csv, study: true}\n"
        f"  out: data/panel.{suffix}\n"
        f"panel: data/panel.{suffix}\n"
        "out_dir: outputs\n"
        "reps: 0\n"
        "analyses:\n  - {name: coverage}\n",
        encoding="utf-8",
    )
    inputs = set(study.rglob("*"))
    config = str(study / "study.yaml")
    assert extract_cli(["--config", config, "--home", str(home.root), "--public-deposit"]) == 0
    assert run_study_cli(["--config", config]) == 0

    written = sorted(p for p in set(study.rglob("*")) - inputs if p.is_file())
    names = {p.name for p in written}
    assert {
        f"panel.{suffix}", f"panel_public.{suffix}", f"panel.{suffix}.provenance.json",
        f"panel.{suffix}.public_deposit.json", "panel_public.datapackage.json", "run_manifest.json",
        "replication_report.md",
    } <= names
    assert scan(written, [study, home.root, Path.home()]) == []

    provenance = json.loads((study / "data" / f"panel.{suffix}.provenance.json").read_text(encoding="utf-8"))
    assert provenance["schema_version"] == "1.1"
    assert provenance["data_home"] == "$CAUSATERRA_HOME"
    assert provenance["config"]["universe"] == "data/universe.csv"
    assert provenance["config"]["overlays"][0]["file"] == "$CAUSATERRA_HOME/processed/shocks.csv"
    assert [r["path"] for r in provenance["study_inputs"]] == ["data/universe.csv", "data/rules.csv", "data/own.csv"]
    for record in provenance["study_inputs"]:
        data = (study / record["path"]).read_bytes()
        assert record["sha256"] == hashlib.sha256(data).hexdigest()
        assert record["size_bytes"] == len(data)


def test_external_inputs_with_one_name_are_both_listed(local, tmp_path):
    home, study = local
    universe = tmp_path / "one" / "input.csv"
    rules = tmp_path / "two" / "input.csv"
    universe.parent.mkdir()
    rules.parent.mkdir()
    _universe(universe)
    rules.write_text(RULES_CSV, encoding="utf-8")
    out = extract_panel(
        # A `Path` in the settings, and a data home inside no other folder.
        {"universe": universe, "regime_rules": "../two/input.csv", "ex_ante_base_years": [2018], "out": "p.csv"},
        study_dir=study,
        home=home,
    )
    text = Path(f"{out}.provenance.json").read_text(encoding="utf-8")
    records = json.loads(text)["study_inputs"]
    assert [r["path"] for r in records] == ["<external>/input.csv", "<external>/input.csv"]
    assert [r["sha256"] for r in records] == [
        hashlib.sha256(p.read_bytes()).hexdigest() for p in (universe, rules)
    ]
    assert json.loads(text)["config"]["universe"] == "<external>/input.csv"
    assert scan([Path(f"{out}.provenance.json")], [study, home.root, Path.home()]) == []


@pytest.mark.parametrize("kind", ["json", "json-key", "parquet", "parquet-column", "csv", "md"])
def test_the_scan_catches_a_planted_leak(tmp_path, kind):
    folder = tmp_path / "study"
    forms = _forms(folder) + ([str(folder).upper()] if WINDOWS else [])
    for number, form in enumerate(forms):
        path = tmp_path / f"planted{number}.{kind.split('-')[0]}"
        leak = f"read {form} here"
        if kind == "json":
            path.write_text(json.dumps({"note": [leak]}), encoding="utf-8")
        elif kind == "json-key":
            path.write_text(json.dumps({leak: 1}), encoding="utf-8")
        elif kind == "parquet":
            pd.DataFrame({"note": [leak]}).to_parquet(path, index=False)
        elif kind == "parquet-column":
            pd.DataFrame({leak: [1]}).to_parquet(path, index=False)
        else:
            path.write_bytes(leak.encode("utf-8"))
        assert scan([path], [folder]), f"{kind}: {form} was missed"
