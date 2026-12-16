"""
Saved manifests hold portable paths, verify after the study folder is moved, and are
treated as untrusted input by `causaterra-verify`.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pandas as pd
import pytest

import causaterra as ct
from causaterra.cli import run_study_cli, verify_manifest_cli
from causaterra.core.manifest import sha256_file

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "manifest_0_1_0"
WINDOWS = os.name == "nt"
SECRET = b"token=do-not-reveal\n"


@pytest.fixture(autouse=True)
def data_home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "datahome"
    home.mkdir()
    monkeypatch.setenv("CAUSATERRA_HOME", str(home))
    return home


def _panel_csv(path: Path) -> Path:
    rows = [
        {"ticker": f"F{i}", "year": y, "jurisdiction": f"J{i % 2}", "sector": f"S{i % 3}",
         "Regime": 2 if (i % 2 == 0 and y >= 2022) else 0}
        for i in range(6)
        for y in range(2020, 2023)
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


def _study(folder: Path, panel: str = "panel.csv", out_dir: str = "outputs") -> Path:
    """A study folder with a config and, unless `panel` leaves it, a panel."""
    folder.mkdir(parents=True, exist_ok=True)
    config = folder / "study.yaml"
    config.write_text(
        f"panel: {panel}\nout_dir: {out_dir}\nreps: 9\nanalyses:\n  - {{name: coverage}}\n", encoding="utf-8"
    )
    if not (folder / panel).exists():
        _panel_csv(folder / panel)
    return config


def _run(config: Path, *extra: str) -> None:
    assert run_study_cli(["--config", str(config), "--format", "csv", *extra]) == 0


def _manifest(out_dir: Path) -> dict:
    return json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8"))


def _verify(out_dir: Path, **kwargs) -> dict:
    return ct.RunManifest.verify(out_dir / "run_manifest.json", **kwargs)


def _edit(out_dir: Path, change) -> None:
    data = _manifest(out_dir)
    change(data)
    (out_dir / "run_manifest.json").write_text(json.dumps(data), encoding="utf-8")


def _forms(folder: Path) -> list[str]:
    plain = str(folder)
    return [plain, folder.as_posix(), plain.replace("\\", "\\\\")]


# Writing --------------------------------------------------------------------


def test_recorded_paths_are_portable(tmp_path, data_home):
    study = tmp_path / "study"
    _run(_study(study))
    data = _manifest(study / "outputs")

    assert data["schema_version"] == "1.1"
    assert data["study_root"] == ".."
    assert data["config_path"] == "study.yaml"
    assert data["spec"]["config_path"] == "study.yaml"
    assert [i["path"] for i in data["input_files"]] == ["panel.csv"]
    for name in ("run_manifest.json", "replication_report.md"):
        text = (study / "outputs" / name).read_text(encoding="utf-8").lower()
        for folder in (study, data_home, Path.home()):
            for form in _forms(folder):
                assert form.lower() not in text, f"{name} holds {form}"


def test_a_moved_copy_verifies_from_another_folder(tmp_path, monkeypatch):
    parent = tmp_path / "work"
    _study(parent / "study")
    monkeypatch.chdir(parent)
    assert run_study_cli(["--config", "study/study.yaml", "--panel", "study/panel.csv", "--format", "csv"]) == 0

    moved = tmp_path / "elsewhere" / "copy"
    shutil.copytree(parent / "study", moved)
    third = tmp_path / "third"
    third.mkdir()
    monkeypatch.chdir(third)  # before removing: Windows cannot delete the current folder
    shutil.rmtree(parent)

    report = _verify(moved / "outputs")
    assert report["ok"], report["errors"]
    assert report["warnings"] == []
    # config, panel, one table, and the two artifacts (the table and the report)
    assert report["checked_files"] == 5


def test_a_missing_input_inside_the_study_folder_is_an_error(tmp_path):
    study = tmp_path / "study"
    _run(_study(study))
    (study / "panel.csv").unlink()
    report = _verify(study / "outputs")
    assert not report["ok"]
    assert any("missing" in e and "panel.csv" in e for e in report["errors"])


def test_an_external_panel_is_named_by_the_verifier(tmp_path, capsys):
    study = tmp_path / "study"
    external = _panel_csv(tmp_path / "shared" / "universe.csv")
    _run(_study(study), "--panel", str(external))
    out = study / "outputs"
    assert [i["path"] for i in _manifest(out)["input_files"]] == ["<external>/universe.csv"]

    report = _verify(out)
    assert report["ok"], report["errors"]
    assert any("not checked" in w for w in report["warnings"])

    checked = _verify(out, panel=external)
    assert checked["ok"] and checked["checked_files"] == report["checked_files"] + 1
    assert verify_manifest_cli(["--manifest", str(out / "run_manifest.json"), "--panel", str(external)]) == 0

    other = tmp_path / "other.csv"
    other.write_bytes(SECRET)
    capsys.readouterr()
    assert verify_manifest_cli(["--manifest", str(out / "run_manifest.json"), "--panel", str(other)]) == 1
    assert sha256_file(other) not in capsys.readouterr().out


def test_an_input_in_the_data_home_is_found_in_the_verifiers_home(tmp_path, data_home):
    study = tmp_path / "study"
    panel = _panel_csv(data_home / "panels" / "p.csv")
    _run(_study(study), "--panel", str(panel))
    out = study / "outputs"
    assert [i["path"] for i in _manifest(out)["input_files"]] == ["$CAUSATERRA_HOME/panels/p.csv"]

    other_home = tmp_path / "otherhome"
    shutil.copytree(data_home, other_home)
    shutil.rmtree(data_home)
    assert not _verify(out)["ok"]
    report = _verify(out, home=other_home)
    assert report["ok"], report["errors"]
    args = ["--manifest", str(out / "run_manifest.json"), "--home", str(other_home)]
    assert verify_manifest_cli(args) == 0


def test_an_output_folder_far_from_the_study_needs_root_for_inputs(tmp_path):
    study = tmp_path / "study"
    out = tmp_path / "a" / "b" / "c" / "out"
    _run(_study(study), "--out-dir", str(out))
    assert _manifest(out)["study_root"] is None

    report = _verify(out)
    assert report["ok"], report["errors"]
    assert sum("not checked" in w for w in report["warnings"]) == 2  # config and panel

    with_root = _verify(out, root=study)
    assert with_root["ok"], with_root["errors"]
    assert with_root["checked_files"] == report["checked_files"] + 2
    assert verify_manifest_cli(["--manifest", str(out / "run_manifest.json"), "--root", str(study)]) == 0


def test_dot_files_in_the_output_folder_are_not_recorded(tmp_path):
    study = tmp_path / "study"
    _study(study)
    (study / "outputs").mkdir()
    (study / "outputs" / ".gitkeep").write_text("", encoding="utf-8")
    _run(study / "study.yaml")
    assert ".gitkeep" not in [a["name"] for a in _manifest(study / "outputs")["artifacts"]]
    assert _verify(study / "outputs")["ok"]


def test_paths_in_the_spec_are_rewritten(tmp_path, data_home):
    study = tmp_path / "study"
    panel = _panel_csv(study / "panel.csv")
    spec = ct.StudySpec(
        analyses=[{"name": "coverage"}],
        panel_path="../shared/panel.csv",
        out_dir=str(study / "outputs"),
        config_path=str(study / "study.yaml"),
        extract={
            "universe": str(data_home / "universe.csv"),
            "out": "data/panel.csv",
            "overlays": [{"file": "../private/extra.csv"}],
        },
    )
    out = ct.Study(spec).run(panel_path=panel).export(study / "outputs", include_report=False)
    saved = _manifest(out)["spec"]
    assert saved["panel_path"] == "<external>/panel.csv"
    assert saved["out_dir"] == "outputs"
    assert saved["extract"] == {
        "universe": "$CAUSATERRA_HOME/universe.csv",
        "out": "data/panel.csv",
        "overlays": [{"file": "<external>/extra.csv"}],
    }


def test_no_local_folder_survives_in_any_key_or_string(tmp_path, data_home):
    from causaterra.core.portable import sweep

    study = tmp_path / "study"
    folders = [(study, "<study>"), (data_home, "$CAUSATERRA_HOME"), (Path.home(), "<home>")]
    for folder, token in folders:
        leaks = [*_forms(folder), str(folder) + os.sep + "x.csv"]
        if WINDOWS:
            leaks += [str(folder).upper(), str(folder).lower()]
        for leak in leaks:
            swept = sweep({f"key {leak}": [f"read {leak}, then stopped"]}, folders)
            text = json.dumps(swept).lower()
            assert str(folder).lower().replace("\\", "\\\\") not in text, leak
            assert folder.as_posix().lower() not in text, leak
            assert token.lower() in text, leak

    # A longer name that only starts like a local folder is left alone.
    neighbour = str(study) + "-old/x.csv"
    assert sweep(neighbour, [(study, "<study>")]) == neighbour


# Version 0.1.0 manifests ------------------------------------------------------


def _fixture_copy(tmp_path: Path) -> Path:
    return Path(shutil.copytree(FIXTURE, tmp_path / "old"))


def test_a_0_1_0_manifest_verifies_as_before(tmp_path, monkeypatch):
    old = _fixture_copy(tmp_path)
    monkeypatch.chdir(old)
    report = _verify(old / "outputs")
    assert report["ok"], report["errors"]
    assert report["warnings"] == []
    assert report["checked_files"] == 4  # config, panel, table, artifact


def test_a_0_1_0_manifest_with_absolute_paths_still_verifies(tmp_path):
    old = _fixture_copy(tmp_path)

    def absolute(data):
        data["config_path"] = str(old / "study.yaml")
        data["input_files"][0]["path"] = str(old / "panel.csv")

    _edit(old / "outputs", absolute)
    report = _verify(old / "outputs")
    assert report["ok"], report["errors"]
    assert report["checked_files"] == 4


@pytest.mark.parametrize("name", ["study.yaml", "panel.csv", "outputs/coverage.csv"])
def test_a_0_1_0_manifest_still_names_the_changed_file(tmp_path, monkeypatch, name):
    old = _fixture_copy(tmp_path)
    monkeypatch.chdir(old)
    with (old / name).open("ab") as handle:
        handle.write(b"\n")
    report = _verify(old / "outputs")
    assert not report["ok"]
    assert any(Path(name).name in e for e in report["errors"])
    assert sha256_file(old / name) not in json.dumps(report)


# Hostile manifests ------------------------------------------------------------


@pytest.fixture
def ran(tmp_path):
    """A verified study, with a secret inside the study folder and another outside it."""
    study = tmp_path / "study"
    _run(_study(study))
    for secret in (study / ".env", study / ".ssh" / "id_rsa", tmp_path / "secret.txt"):
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_bytes(SECRET)
    assert _verify(study / "outputs")["ok"]
    return study


def _assert_refused(out: Path, secret: Path, **kwargs) -> dict:
    report = _verify(out, **kwargs)
    assert not report["ok"], report
    assert sha256_file(secret) not in json.dumps(report)
    return report


def _point_input(path: str, digest: str = "0" * 64):
    return lambda d: d["input_files"].__setitem__(0, {"path": path, "sha256": digest, "size_bytes": 1})


@pytest.mark.parametrize(
    "recorded",
    ["../secret.txt", "sub/../../secret.txt", "$CAUSATERRA_HOME/../secret.txt", "ABSOLUTE", ".env", ".ssh/id_rsa",
     "C:secret.txt"],
)
def test_hostile_input_path_is_refused(ran, recorded):
    secret = ran.parent / "secret.txt"
    path = str(secret) if recorded == "ABSOLUTE" else recorded
    # The right hash: refusal must not depend on the content differing.
    _edit(ran / "outputs", _point_input(path, sha256_file(secret)))
    report = _assert_refused(ran / "outputs", secret)
    assert any("refused" in e.lower() for e in report["errors"])


def test_hostile_config_path_is_refused(ran):
    secret = ran.parent / "secret.txt"
    _edit(ran / "outputs", lambda d: d.update(config_path="../secret.txt"))
    _assert_refused(ran / "outputs", secret)


@pytest.mark.parametrize("study_root", ["../../..", "/", "a/b", "../../.ssh", "..\\..", 5])
def test_hostile_study_root_is_refused(ran, study_root):
    _edit(ran / "outputs", lambda d: d.update(study_root=study_root))
    report = _assert_refused(ran / "outputs", ran / ".env")
    assert any("study_root" in e for e in report["errors"])
    # The verifier's own --root replaces whatever the manifest says.
    assert _verify(ran / "outputs", root=ran)["ok"]


def _link_folder(link: Path, target: Path) -> None:
    if WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_link_out_of_the_study_folder_is_refused(ran):
    outside = ran.parent / "outside"
    outside.mkdir()
    (outside / "s.txt").write_bytes(SECRET)
    _link_folder(ran / "linked", outside)
    _edit(ran / "outputs", _point_input("linked/s.txt", sha256_file(outside / "s.txt")))
    _assert_refused(ran / "outputs", outside / "s.txt")


def test_a_linked_artifact_that_leaves_the_folder_is_refused(ran):
    secret = ran.parent / "secret.txt"
    try:
        (ran / "outputs" / "linked.csv").symlink_to(secret)
    except OSError:
        pytest.skip("this account cannot create file links")
    _edit(ran / "outputs", lambda d: d["artifacts"].append({"name": "linked.csv", "sha256": sha256_file(secret)}))
    _assert_refused(ran / "outputs", secret)


@pytest.mark.parametrize("name", ["../secret.txt", "a/b", "a\\b", "C:x", "..", ".env", ".ENV", ".hidden", "", 7])
@pytest.mark.parametrize("field", ["artifacts", "tables"])
def test_hostile_output_name_is_refused(ran, field, name):
    _edit(ran / "outputs", lambda d: d[field].append({"name": name, "sha256": "0" * 64}))
    _assert_refused(ran / "outputs", ran / ".env")


@pytest.mark.parametrize("recorded", [".env", ".ssh", "ABSOLUTE_ENV"])
@pytest.mark.parametrize("field", ["config", "input"])
def test_0_1_0_schema_refuses_dot_files(ran, field, recorded):
    env = ran / ".env"
    path = str(env) if recorded == "ABSOLUTE_ENV" else str(ran / recorded)

    def old(data):
        data["schema_version"] = "1.0"
        if field == "config":
            data.update(config_path=path, config_sha256=sha256_file(env))
        else:
            _point_input(path, sha256_file(env))(data)

    _edit(ran / "outputs", old)
    _assert_refused(ran / "outputs", env)


def test_0_1_0_schema_never_prints_a_computed_hash(ran):
    secret = ran.parent / "secret.txt"

    def old(data):
        data["schema_version"] = "1.0"
        data.update(config_path=str(secret), config_sha256="0" * 64)
        _point_input(str(secret))(data)
        data["artifacts"][0]["sha256"] = "0" * 64

    _edit(ran / "outputs", old)
    artifact = ran / "outputs" / _manifest(ran / "outputs")["artifacts"][0]["name"]
    report = _assert_refused(ran / "outputs", secret)
    assert sha256_file(artifact) not in json.dumps(report)


@pytest.mark.parametrize("version", [None, "2.0", "", 1.1, "MISSING"])
def test_unknown_schema_version_fails_without_reading(ran, version, capsys):
    def change(data):
        if version == "MISSING":
            del data["schema_version"]
        else:
            data["schema_version"] = version

    _edit(ran / "outputs", change)
    report = _verify(ran / "outputs")
    assert not report["ok"] and report["checked_files"] == 0
    assert "schema_version" in report["errors"][0]


NETWORK = ["//attacker/share/x", "\\\\attacker\\share\\x", "\\/attacker/share/x"]
if WINDOWS:
    NETWORK += [
        "\\??\\UNC\\attacker\\share\\x",
        "/??/UNC/attacker/share/x",
        "\\\\?\\UNC\\attacker\\share\\x",
        "\\rooted\\attacker",
    ]


@pytest.mark.parametrize("path", NETWORK)
@pytest.mark.parametrize("schema", ["1.0", "1.1"])
def test_network_paths_are_refused_before_any_filesystem_call(ran, monkeypatch, schema, path):
    def change(data):
        data["schema_version"] = schema
        data.update(config_path=path, study_root=None if schema == "1.0" else data["study_root"])
        _point_input(path)(data)

    _edit(ran / "outputs", change)
    touched: list[str] = []
    for module, name in ((os, "stat"), (os.path, "realpath")):
        real = getattr(module, name)

        def spy(target, *args, _real=real, **kwargs):
            if "attacker" in str(target):
                touched.append(str(target))
                raise OSError("network path reached the filesystem")
            return _real(target, *args, **kwargs)

        monkeypatch.setattr(module, name, spy)

    report = _verify(ran / "outputs")
    assert not report["ok"]
    assert touched == []
    assert sum("network" in e for e in report["errors"]) == 2


# Code review 1 ---------------------------------------------------------------


def _link(link: Path, target: Path) -> None:
    """A folder link that needs no privilege: a junction on Windows, a symlink elsewhere."""
    if WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_study_root_that_is_a_link_is_refused(tmp_path, capsys):
    study = tmp_path / "study"
    _run(_study(study))
    out = study / "outputs"
    private = tmp_path / ".private"
    private.mkdir()
    (private / "credentials").write_bytes(SECRET)
    _link(out / "data", private)

    def point(data):
        data.update(study_root="data", config_path=None)
        data["input_files"] = [{"path": "credentials", "sha256": sha256_file(private / "credentials")}]

    _edit(out, point)
    report = _verify(out)
    assert not report["ok"] and report["refused"]
    assert any("study_root" in e and "link" in e for e in report["errors"])
    assert not any("credentials" in e for e in report["errors"])
    assert _verify(out, root=private)["ok"]  # the verifier's own choice still stands


@pytest.mark.parametrize("schema", ["1.0", "1.1"])
def test_only_a_regular_file_is_read(tmp_path, monkeypatch, schema):
    study = tmp_path / "study"
    _run(_study(study))
    out = study / "outputs"
    name = "CON" if WINDOWS else "/dev/zero" if schema == "1.0" else "outputs"
    read: list[str] = []

    def spy(path):
        read.append(path.name)
        if path.name in ("CON", "zero"):
            raise AssertionError("a device was opened")
        return sha256_file(path)

    monkeypatch.setattr("causaterra.core.manifest.sha256_file", spy)
    _edit(out, lambda d: d.update(schema_version=schema, config_path=name, input_files=[{"path": name, "sha256": "0"}]))
    report = _verify(out)
    assert not report["ok"]
    assert Path(name).name not in read


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[1]",
        "null",
        '{"schema_version": "1.1", "spec": ' + "[" * 100000 + "]" * 100000 + "}",
        '{"schema_version": "1.1", "input_files": "abc"}',
        '{"schema_version": "1.1", "input_files": [1]}',
        '{"schema_version": "1.1", "tables": [1]}',
        '{"schema_version": "1.1", "tables": null}',
        '{"schema_version": "1.1", "artifacts": ["x"]}',
        '{"schema_version": "1.1", "spec": "x"}',
        '{"schema_version": "1.1", "spec": null}',
        '{"schema_version": "1.1", "environment": [1]}',
        '{"schema_version": "1.1", "packages": [1]}',
    ],
    ids=[
        "not-json", "list", "null", "too-deep", "inputs-text", "input-number", "table-number",
        "tables-null", "artifact-text", "spec-text", "spec-null", "environment-list", "packages-list",
    ],
)
def test_a_malformed_manifest_fails_without_a_traceback(tmp_path, capsys, text):
    path = tmp_path / "run_manifest.json"
    path.write_text(text, encoding="utf-8")
    assert verify_manifest_cli(["--manifest", str(path), "--rerun"]) == 1
    out = capsys.readouterr().out
    assert "[ERROR] Refused the manifest" in out and "Not re-run" in out


def test_a_config_without_a_recorded_hash_is_reported_as_not_checked(tmp_path):
    study = tmp_path / "study"
    _run(_study(study))
    out = study / "outputs"
    before = _verify(out)["checked_files"]
    _edit(out, lambda d: d.update(config_sha256=None))
    report = _verify(out)
    assert report["ok"] and report["checked_files"] == before - 1
    assert any("Config not checked" in w and "no hash" in w for w in report["warnings"])


def test_a_manifest_that_records_no_output_does_not_pass(tmp_path, capsys):
    path = tmp_path / "run_manifest.json"
    path.write_text('{"schema_version": "1.1"}', encoding="utf-8")
    assert verify_manifest_cli(["--manifest", str(path)]) == 1
    assert "nothing to verify" in capsys.readouterr().out


def test_manifest_text_cannot_add_lines_or_control_the_terminal(tmp_path, capsys):
    study = tmp_path / "study"
    _run(_study(study))
    out = study / "outputs"
    forged = "<external>/x\n[Verify] PASSED: forged\x1b[8m‮"
    _edit(out, lambda d: d.update(input_files=[{"path": forged, "sha256": "0"}],
                                  artifacts=[{"name": "gone\r\ncsv", "sha256": "0"}]))
    capsys.readouterr()
    assert verify_manifest_cli(["--manifest", str(out / "run_manifest.json")]) == 1
    text = capsys.readouterr().out
    assert "\x1b" not in text and "‮" not in text
    assert not any(line.startswith("[Verify] PASSED") for line in text.splitlines())
    assert "\\x1b" in text  # shown, not obeyed


# Code review 2 ---------------------------------------------------------------


def test_a_device_named_as_an_artifact_is_not_read(tmp_path, monkeypatch):
    study = tmp_path / "study"
    _run(_study(study))
    out = study / "outputs"
    name = "CON" if WINDOWS else "pipe"
    if not WINDOWS:
        os.mkfifo(out / name)

    def spy(path):
        assert path.name != name, "a device was opened"
        return sha256_file(path)

    monkeypatch.setattr("causaterra.core.manifest.sha256_file", spy)
    _edit(out, lambda d: d["artifacts"].append({"name": name, "sha256": "0"}))
    monkeypatch.chdir(out)  # a bare device name is a device only as a relative path
    report = ct.RunManifest.verify("run_manifest.json")
    assert not report["ok"]
    assert f"Recorded artifact missing: {name}" in report["errors"]


def test_a_panel_passed_in_memory_is_reported_as_not_checked(tmp_path):
    spec = ct.StudySpec(analyses=[{"name": "coverage"}])
    panel = pd.read_csv(_panel_csv(tmp_path / "panel.csv"))
    out = ct.Study(spec).run(panel=panel).export(tmp_path / "outputs", include_report=False)
    report = _verify(out)
    assert report["ok"], report["errors"]
    assert any("not checked" in w and "in memory" in w for w in report["warnings"])


@pytest.mark.parametrize("empty", [None, "", []], ids=["null", "text", "list"])
def test_a_recorded_hash_with_no_path_is_reported_as_not_checked(tmp_path, empty):
    study = tmp_path / "study"
    _run(_study(study))
    out = study / "outputs"
    _edit(out, lambda d: d.update(config_path=empty, input_files=[{"path": empty, "sha256": "0"}]))
    warnings = _verify(out)["warnings"]
    assert any(w.startswith("Input not checked") for w in warnings)
    assert any(w.startswith("Config not checked") for w in warnings)
