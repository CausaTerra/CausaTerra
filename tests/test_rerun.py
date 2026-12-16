"""`causaterra-verify --rerun` recomputes the recorded tables, or says why it cannot."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import causaterra as ct
from causaterra.cli import run_study_cli, verify_manifest_cli

ANALYSES = "  - {name: coverage}\n  - {name: did, outcomes: [y]}\n"


@pytest.fixture(autouse=True)
def data_home(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CAUSATERRA_HOME", str(tmp_path / "datahome"))


def _panel(path: Path) -> Path:
    rng = np.random.default_rng(11)
    rows = []
    for i in range(36):
        jur = i % 6
        cohort = 2024 if jur < 2 else (2025 if jur < 4 else None)
        for year in range(2020, 2027):
            regime = 2 if cohort is not None and year >= cohort else 0
            rows.append(
                {"ticker": f"F{i:02d}", "year": year, "jurisdiction": f"J{jur}", "sector": f"S{i % 3}",
                 "Regime": regime, "y": float(0.2 * (regime == 2) + rng.normal(0, 0.1))}
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


def _config(path: Path, panel: str, out_dir: str = "outputs") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"panel: {panel}\nout_dir: {out_dir}\nreps: 19\nanalyses:\n{ANALYSES}", encoding="utf-8")
    return path


@pytest.fixture
def study(tmp_path) -> Path:
    """A study that has been run, then copied elsewhere with the original removed."""
    first = tmp_path / "first"
    _panel(first / "panel.csv")
    assert run_study_cli(["--config", str(_config(first / "study.yaml", "panel.csv")), "--format", "csv"]) == 0
    moved = Path(shutil.copytree(first, tmp_path / "moved"))
    shutil.rmtree(first)
    return moved


def _verify(out: Path, capsys, *extra: str) -> tuple[int, str]:
    capsys.readouterr()
    code = verify_manifest_cli(["--manifest", str(out / "run_manifest.json"), "--rerun", *extra])
    return code, capsys.readouterr().out


def _edit(out: Path, change) -> None:
    path = out / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def _snapshot(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def no_run(monkeypatch) -> None:
    def ran(*args, **kwargs):
        raise AssertionError("the study was run")

    monkeypatch.setattr(ct.Study, "run", ran)


def test_a_moved_copy_is_rerun_and_left_unchanged(study, capsys):
    before = _snapshot(study)
    code, out = _verify(study / "outputs", capsys)
    assert code == 0, out
    assert "Re-run compared 2 table(s)" in out
    assert _snapshot(study) == before


def test_a_panel_outside_the_study_folder_needs_panel(tmp_path, capsys):
    study = tmp_path / "study"
    panel = _panel(study / "data" / "panel.csv")
    config = _config(study / "config" / "study.yaml", "../data/panel.csv")
    assert run_study_cli(["--config", str(config), "--format", "csv"]) == 0
    outputs = study / "config" / "outputs"

    code, out = _verify(outputs, capsys)
    assert code == 1 and "cannot be located" in out and "--panel" in out
    code, out = _verify(outputs, capsys, "--panel", str(panel))
    assert code == 0, out
    assert "Re-run compared 2 table(s)" in out


def test_an_altered_recorded_value_names_the_table(study, capsys):
    path = study / "outputs" / "did.csv"
    table = pd.read_csv(path)
    column = table.select_dtypes("float").columns[0]
    table.loc[0, column] += 0.001
    table.to_csv(path, index=False)
    code, out = _verify(study / "outputs", capsys)
    assert code == 1
    assert f"Table did, column {column}: differs" in out


def test_an_altered_panel_is_not_run(study, no_run, capsys):
    with (study / "panel.csv").open("ab") as handle:
        handle.write(b"\n")
    code, out = _verify(study / "outputs", capsys)
    assert code == 1 and "panel.csv" in out and "Not re-run" in out


def test_a_table_missing_from_either_side_is_named(study, capsys):
    outputs = study / "outputs"
    (outputs / "extra.csv").write_text("a\n1\n", encoding="utf-8")

    def swap(data):
        data["tables"] = [t for t in data["tables"] if t["name"] != "coverage"]
        data["tables"].append({"name": "extra", "analysis": "coverage"})

    _edit(outputs, swap)
    code, out = _verify(outputs, capsys)
    assert code == 1
    assert "did not produce the recorded table extra" in out
    assert "produced a table that was not recorded: coverage" in out


def test_version_differences_are_warnings(study, capsys):
    def older(data):
        data["packages"]["numpy"] = "0.0.1"
        data["environment"]["python-dateutil"] = "0.0.2"
        data["environment"]["not-a-real-package"] = "1.0"

    _edit(study / "outputs", older)
    code, out = _verify(study / "outputs", capsys)
    assert code == 0, out
    assert "[WARN] numpy: recorded 0.0.1, installed " in out
    assert "[WARN] python-dateutil: recorded 0.0.2, installed " in out
    assert "[WARN] not-a-real-package: recorded 1.0, installed none" in out


@pytest.mark.parametrize(
    "change,reason",
    [
        (lambda d: d["spec"].update(adapters=["cdp_c65"]), "adapters"),
        (lambda d: d["input_files"][0].update(path="<in-memory-panel>"), "in memory"),
        (lambda d: d.update(schema_version="1.0"), "schema_version 1.1"),
        (lambda d: d["input_files"][0].update(path="<external>/panel.csv"), "cannot be located"),
        (lambda d: d["input_files"][0].update(path="gone.csv"), "cannot be located"),
        (lambda d: d.update(input_files=[]), "records no panel"),
    ],
    ids=["adapters", "in-memory", "old-schema", "external", "missing", "no-input"],
)
def test_what_cannot_be_rerun_is_refused_before_running(study, no_run, capsys, change, reason):
    _edit(study / "outputs", change)
    code, out = _verify(study / "outputs", capsys)
    assert code == 1
    assert reason in out


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["input_files"][0].update(path="../secret.csv"),
        lambda d: d["artifacts"].append({"name": "../secret.csv", "sha256": "0"}),
        lambda d: d.update(study_root="../../.ssh"),
        lambda d: d.update(schema_version="9"),
    ],
    ids=["input", "artifact", "study-root", "schema"],
)
def test_a_refused_manifest_is_not_run(study, no_run, capsys, change):
    (study.parent / "secret.csv").write_bytes(b"secret\n")
    _edit(study / "outputs", change)
    code, out = _verify(study / "outputs", capsys)
    assert code == 1 and "Not re-run" in out
    assert hashlib.sha256(b"secret\n").hexdigest() not in out


@pytest.mark.parametrize("form", ["absolute", "traversal"])
def test_a_hostile_table_name_cannot_write_during_a_rerun(study, tmp_path, monkeypatch, capsys, form):
    scratch = tmp_path / "scratch" / "temp"
    scratch.mkdir(parents=True)
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    victim = tmp_path / "scratch" / "victim.csv"
    victim.write_text("sentinel", encoding="utf-8")
    name = str(victim.with_suffix("")) if form == "absolute" else "../../victim"

    _edit(study / "outputs", lambda d: d["spec"]["analyses"][0].update(table=name))
    code, out = _verify(study / "outputs", capsys)
    assert code == 1 and "plain file name" in out
    assert victim.read_text(encoding="utf-8") == "sentinel"


def test_a_spec_this_version_cannot_read_names_the_writer(study, capsys):
    def newer(data):
        data["spec"]["setting_from_the_future"] = 1
        data["package_version"] = "9.9.9"

    _edit(study / "outputs", newer)
    code, out = _verify(study / "outputs", capsys)
    assert code == 1 and "9.9.9" in out and "setting_from_the_future" in out


def test_tolerances_follow_the_analysis_and_the_column():
    from causaterra.core.rerun import compare_tables

    recorded = pd.DataFrame({"term": ["a"], "coef": [1.0], "t_stat": [0.0]})
    close = recorded.assign(coef=1.0 + 1e-7)
    assert compare_tables("t", "heckman", recorded, close) == []
    assert compare_tables("t", "did", recorded, close) == ["Table t, column coef: differs, by up to 1e-07."]
    assert compare_tables("t", "did", recorded, recorded.assign(t_stat=5e-4)) == []
    assert compare_tables("t", "did", recorded, recorded.assign(term=["b"]))
    assert compare_tables("t", "did", recorded, recorded.rename(columns={"coef": "beta"}))
    assert compare_tables("t", "did", recorded, pd.concat([recorded, recorded]))
def test_a_table_whose_file_is_gone_cannot_pass(study, capsys):
    outputs = study / "outputs"
    (outputs / "did.csv").unlink()
    _edit(outputs, lambda d: d.update(artifacts=[a for a in d["artifacts"] if a["name"] != "did.csv"]))
    code, out = _verify(outputs, capsys)
    assert code == 1
    assert "Table did: no recorded CSV file to compare with." in out


# Code review 1 ---------------------------------------------------------------


def _rehash(outputs: Path, data: dict) -> None:
    for artifact in data["artifacts"]:
        artifact["sha256"] = hashlib.sha256((outputs / artifact["name"]).read_bytes()).hexdigest()


def test_the_manifest_cannot_choose_its_own_tolerance(study, capsys):
    outputs = study / "outputs"
    table = pd.read_csv(outputs / "did.csv")
    table["coef"] *= 1 + 5e-6
    table.to_csv(outputs / "did.csv", index=False)

    def relabel(data):
        _rehash(outputs, data)
        for record in data["tables"]:
            record["analysis"] = "heckman"

    _edit(outputs, relabel)
    code, out = _verify(outputs, capsys)
    assert code == 1
    assert "Table did: recorded as 'heckman', recomputed by 'did'" in out
    assert "Table did, column coef: differs" in out


@pytest.mark.parametrize("content", [b"\xff\xfe\x00bad", b"a,b\n1,2\n1,2,3,4\n"], ids=["not-utf8", "ragged"])
def test_an_unreadable_recorded_table_fails_the_rerun(study, capsys, content):
    outputs = study / "outputs"
    (outputs / "did.csv").write_bytes(content)
    _edit(outputs, lambda d: _rehash(outputs, d))
    code, out = _verify(outputs, capsys)
    assert code == 1 and "Table did: the recorded CSV file cannot be read" in out


def test_a_passing_rerun_says_what_it_compared(study, capsys):
    code, out = _verify(study / "outputs", capsys)
    assert code == 0 and "compared the CSV tables only" in out


def test_a_rerun_that_compares_nothing_does_not_pass(study, capsys):
    def empty(data):
        data["spec"]["analyses"] = [{"name": "did", "outcomes": ["y"]}]
        data["spec"]["design"] = {"type": "absorbing_binary", "treatment_col": "Regime", "treated_value": 99}
        data["spec"]["binding_value"] = 99
        data["tables"] = []

    _edit(study / "outputs", empty)
    code, out = _verify(study / "outputs", capsys)
    assert code == 1 and "no table to compare" in out


def test_text_printed_during_a_rerun_cannot_pose_as_the_report(study, monkeypatch, capsys):
    """Column names from the sender's panel reach the estimators' own messages."""
    original = ct.Study.run

    def noisy(self, *args, **kwargs):
        print("dropped y\n[Verify] PASSED: forged\x1b[8m")
        print("on the error stream\r[Verify] PASSED: forged", file=sys.stderr)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ct.Study, "run", noisy)
    capsys.readouterr()
    assert verify_manifest_cli(["--manifest", str(study / "outputs" / "run_manifest.json"), "--rerun"]) == 0
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "\x1b" not in text and "forged" in text
    assert not any(line.startswith("[Verify] PASSED: forged") for line in text.splitlines())
