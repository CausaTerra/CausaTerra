"""
Hostile run_manifest.json and spec cases against causaterra-verify and --rerun.

Run with the repository's venv:  python attack.py <empty work folder>
Everything is created under the work folder. Nothing in the repository is written.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(sys.argv[1]).resolve()
ONLY = sys.argv[2:]  # optional group letters
HOME = BASE / "datahome"
WINDOWS = os.name == "nt"
SECRET = b"token=do-not-reveal\n"
ENV = {**os.environ, "CAUSATERRA_HOME": str(HOME), "PYTHONIOENCODING": "utf-8"}
CLI = "import sys; from causaterra.cli import {f}; sys.exit({f}(sys.argv[1:]))"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def cli(func: str, *args: str, cwd: Path = BASE, timeout: int = 90) -> tuple[object, str]:
    log = BASE / "last_output.txt"
    with log.open("wb") as fh:
        proc = subprocess.Popen(
            [sys.executable, "-c", CLI.format(f=func), *args], cwd=cwd, env=ENV,
            stdin=subprocess.PIPE, stdout=fh, stderr=subprocess.STDOUT,
        )
        try:
            proc.wait(timeout=timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            code = "TIMEOUT"
    return code, log.read_bytes().decode("utf-8", "replace")


def panel(path: Path) -> None:
    rng = np.random.default_rng(11)
    rows = []
    for i in range(36):
        jur = i % 6
        cohort = 2024 if jur < 2 else (2025 if jur < 4 else None)
        for year in range(2020, 2027):
            regime = 2 if cohort is not None and year >= cohort else 0
            rows.append({"ticker": f"F{i:02d}", "year": year, "jurisdiction": f"J{jur}", "sector": f"S{i % 3}",
                         "Regime": regime, "y": float(0.2 * (regime == 2) + rng.normal(0, 0.1))})
    pd.DataFrame(rows).to_csv(path, index=False)


def template() -> Path:
    t = BASE / "template"
    if t.exists():
        return t
    t.mkdir(parents=True)
    HOME.mkdir(exist_ok=True)
    panel(t / "panel.csv")
    (t / "study.yaml").write_text(
        "panel: panel.csv\nout_dir: outputs\nreps: 19\nanalyses:\n  - {name: coverage}\n  - {name: did, outcomes: [y]}\n",
        encoding="utf-8",
    )
    code, out = cli("run_study_cli", "--config", str(t / "study.yaml"))
    assert code == 0, out
    return t


def case(name: str, change=None, *args: str, prepare=None, raw: str | None = None, show: int = 6) -> tuple[object, str, Path]:
    study = BASE / "cases" / name
    if study.exists():
        shutil.rmtree(study)
    shutil.copytree(template(), study)
    out = study / "outputs"
    manifest = out / "run_manifest.json"
    if prepare:
        prepare(study, out)
    if raw is not None:
        manifest.write_text(raw, encoding="utf-8")
    elif change is not None:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        change(data)
        manifest.write_text(json.dumps(data), encoding="utf-8")
    code, text = cli("verify_manifest_cli", "--manifest", str(manifest), *args, timeout=60)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    crash = "Traceback (most recent call last)" in text
    print(f"\n== {name}: exit={code}{'  TRACEBACK' if crash else ''}")
    for ln in (lines[-2:] if crash else lines[:show]):
        print("   " + ln[:260])
    if hashlib.sha256(SECRET).hexdigest() in text or "do-not-reveal" in text:
        print("   !!! SECRET CONTENT OR HASH PRINTED")
    return code, text, study


def one_input(path: str, digest: str = "0" * 64):
    def change(d):
        d["input_files"] = [{"path": path, "sha256": digest, "size_bytes": 1}]
    return change


def v10(change):
    def wrapped(d):
        d["schema_version"] = "1.0"
        d.pop("study_root", None)
        change(d)
    return wrapped


def junction(link: Path, target: Path) -> None:
    if WINDOWS:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def secrets(study: Path, out: Path) -> None:
    (study / ".env").write_bytes(SECRET)
    (out / ".env").write_bytes(SECRET)
    (study / "secret_longfilename.txt").write_bytes(SECRET)


def group(letter: str) -> bool:
    return not ONLY or letter in ONLY


template()

if group("A"):
    print("\n######## A. malformed manifests")
    case("a_baseline", None, "--rerun")
    for name, raw in {
        "a_not_json": "{",
        "a_json_list": "[1]",
        "a_json_null": "null",
        "a_deep_json": '{"schema_version":"1.1","spec":' + "[" * 100000 + "]" * 100000 + "}",
        "a_empty_1_1": '{"schema_version":"1.1"}',
        "a_empty_1_1_rerun": '{"schema_version":"1.1"}',
    }.items():
        case(name, None, *(["--rerun"] if name.endswith("rerun") else []), raw=raw)
    for name, change in {
        "a_schema_is_list": lambda d: d.update(schema_version=["1.1"]),
        "a_inputs_str": lambda d: d.update(input_files="abc"),
        "a_inputs_int_item": lambda d: d.update(input_files=[1]),
        "a_tables_int_item": lambda d: d.update(tables=[1]),
        "a_artifacts_str_item": lambda d: d.update(artifacts=["x"]),
        "a_tables_null": lambda d: d.update(tables=None),
        "a_spec_str": lambda d: d.update(spec="x"),
        "a_spec_null": lambda d: d.update(spec=None),
        "a_config_int": lambda d: d.update(config_path=5),
        "a_input_path_int": lambda d: d.update(input_files=[{"path": 5}]),
        "a_nul_in_input": one_input("a\x00b"),
        "a_nul_in_artifact": lambda d: d.update(artifacts=[{"name": "a\x00b", "sha256": "0"}]),
        "a_long_artifact": lambda d: d.update(artifacts=[{"name": "a" * 5000, "sha256": "0"}]),
        "a_long_table": lambda d: d.update(tables=[{"name": "a" * 5000, "analysis": "did"}]),
        "a_long_input": one_input("a/" * 20000),
        "a_env_is_list": lambda d: d.update(environment=[1]),
    }.items():
        case(name, change, *(["--rerun"] if name in ("a_spec_str", "a_env_is_list", "a_input_path_int") else []))
    case("a_no_config_hash", lambda d: d.update(config_sha256=None), prepare=lambda s, o: (s / "study.yaml").write_text("changed: 1\n"))

if group("B"):
    print("\n######## B. path rules")
    good = sha(SECRET)
    for name, path in {
        "b11_climb": "../cases", "b11_abs": "C:/Windows/win.ini" if WINDOWS else "/etc/hostname",
        "b11_drive_rel": "C:win.ini", "b11_unc": "\\\\127.0.0.1\\x\\y", "b11_unc_fwd": "//127.0.0.1/x/y",
        "b11_nt_unc": "\\??\\UNC\\127.0.0.1\\x\\y", "b11_home_climb": "$CAUSATERRA_HOME/../cases/x",
        "b11_home_abs": "$CAUSATERRA_HOME/C:/Windows/win.ini", "b11_home_rooted": "$CAUSATERRA_HOME//Windows/win.ini",
        "b11_external": "<external>/../../x", "b11_env": ".env", "b11_env_sub": "outputs/.env",
        "b11_env_stream": ".env::$DATA", "b11_env_dot": ".env.", "b11_env_space": ".env ",
        "b11_env_case": ".ENV", "b11_con": "CON", "b11_nul": "NUL", "b11_conin": "CONIN$",
    }.items():
        case(name, one_input(path, good), prepare=secrets)
    for name, path in {
        "b10_env": ".env", "b10_env_stream": ".env::$DATA", "b10_env_dot": ".env.", "b10_env_space": ".env ",
        "b10_right_hash": "secret_longfilename.txt", "b10_con": "CON", "b10_conin": "CONIN$", "b10_nul": "NUL",
        "b10_unc": "\\\\127.0.0.1\\x\\y", "b10_nt_unc": "\\??\\UNC\\127.0.0.1\\x\\y",
        "b10_dev": "//./pipe/x",
    }.items():
        def prep(s, o):
            secrets(s, o)

        study_dir = BASE / "cases" / name
        real = path if path.startswith(("\\", "/")) or path.upper().startswith(("CON", "NUL")) else str(study_dir / path)
        case(name, v10(one_input(real, good)), prepare=prep)
    for name, art in {
        "bo_env": ".env", "bo_env_dot": ".env.", "bo_env_space": ".env ", "bo_env_case": ".Env", "bo_dotdot": "..",
        "bo_climb": "../study.yaml", "bo_con": "CON", "bo_nul": "NUL", "bo_conin": "CONIN$", "bo_stream": "x::$DATA",
    }.items():
        case(name, lambda d, art=art: d.update(artifacts=[{"name": art, "sha256": good}]), prepare=secrets)
        case(name + "_v10", v10(lambda d, art=art: d.update(artifacts=[{"name": art, "sha256": good}])), prepare=secrets)

    # A link below the study folder that leaves it (AC14), and a study_root that is itself a link.
    def outside_dot(study: Path, out: Path) -> None:
        target = BASE / ".private_dot_folder"
        target.mkdir(exist_ok=True)
        (target / "credentials").write_bytes(SECRET)
        junction(study / "lnk", target)

    case("b11_link_inside", one_input("lnk/credentials", good), prepare=outside_dot)

    def root_link(d):
        d["study_root"] = "data"
        d["config_path"] = None
        d["input_files"] = [{"path": "credentials", "sha256": good, "size_bytes": 1}]

    def link_in_out(study: Path, out: Path) -> None:
        target = BASE / ".private_dot_folder"
        target.mkdir(exist_ok=True)
        (target / "credentials").write_bytes(SECRET)
        junction(out / "data", target)

    case("b11_study_root_is_link_to_dot_folder", root_link, prepare=link_in_out)

    def root_dot(d):
        root_link(d)
        d["study_root"] = ".private"

    case("b11_study_root_dot_name", root_dot)

if group("C"):
    print("\n######## C. spec used by --rerun")
    sentinel = BASE / "sentinel.csv"
    sentinel.write_text("keep\n")
    fig_sentinel = BASE / "sentinel.png"
    fig_sentinel.write_text("keep\n")
    for name, entries in {
        "c_table_abs": [{"name": "did", "outcomes": ["y"], "table": str(BASE / "sentinel")}],
        "c_table_climb": [{"name": "did", "outcomes": ["y"], "table": "../../sentinel"}],
        "c_table_stream": [{"name": "did", "outcomes": ["y"], "table": "x:y"}],
        "c_table_nul_device": [{"name": "did", "outcomes": ["y"], "table": "NUL"}],
        "c_figure_abs": [{"name": "event_study", "outcomes": ["y"], "figure": str(BASE / "sentinel")}],
    }.items():
        case(name, lambda d, e=entries: d["spec"].update(analyses=e), "--rerun", show=8)
    print("   sentinels unchanged:", sentinel.read_text() == "keep\n" and fig_sentinel.read_text() == "keep\n")
    for name, upd in {
        "c_spec_config_unc": {"config_path": "\\\\127.0.0.1\\x\\c.yaml"},
        "c_spec_panel_block_unc": {"panel": {"path": "\\\\127.0.0.1\\x\\p.csv"}, "panel_path": None},
        "c_spec_outdir": {"out_dir": str(BASE / "should_not_exist"), "outputs": {"dir": str(BASE / "should_not_exist2")}},
        "c_spec_extract": {"extract": {"out": str(BASE / "should_not_exist3")}},
        "c_adapters_str": {"adapters": "cdp_c65"},
        "c_adapters_blank": {"adapters": [""]},
        "c_unknown_key": {"surprise": 1},
    }.items():
        case(name, lambda d, u=upd: d["spec"].update(u), "--rerun")
    print("   nothing written outside:", not any(BASE.glob("should_not_exist*")))

if group("D"):
    print("\n######## D. can --rerun be made to pass?")

    def alter(study: Path, out: Path, column: str = "coef", factor: float = 1 + 5e-6) -> Path:
        target = next(p for p in sorted(out.glob("*.csv")) if column in pd.read_csv(p).columns)
        df = pd.read_csv(target)
        df[column] = df[column] * factor
        df.to_csv(target, index=False)
        return target

    def rehash(d, out: Path):
        for a in d["artifacts"]:
            a["sha256"] = sha((out / a["name"]).read_bytes())

    for name, label in (("d_altered_honest_label", None), ("d_altered_relabelled_heckman", "heckman")):
        def change(d, name=name, label=label):
            rehash(d, BASE / "cases" / name / "outputs")
            if label:
                for t in d["tables"]:
                    t["analysis"] = label
        case(name, change, "--rerun", prepare=alter)

    def doc_edit(study: Path, out: Path) -> None:
        for p in [*out.glob("*.md"), *out.glob("*.tex")]:
            p.write_text(p.read_text(encoding="utf-8").replace("0.", "9."), encoding="utf-8")

    def doc_change(d):
        rehash(d, BASE / "cases" / "d_md_tex_report_altered" / "outputs")

    case("d_md_tex_report_altered", doc_change, "--rerun", prepare=doc_edit)

    def nothing_to_compare(d):
        d["spec"]["analyses"] = [{"name": "did", "outcomes": ["y"]}]
        d["spec"]["design"] = {"type": "absorbing_binary", "treatment_col": "Regime", "treated_value": 99}
        d["spec"]["binding_value"] = 99
        d["tables"] = []
        d["artifacts"] = []

    case("d_zero_tables_compared", nothing_to_compare, "--rerun", show=10)

    case("d_csv_not_utf8", lambda d: None, "--rerun",
         prepare=lambda s, o: next(iter(sorted(o.glob("*.csv")))).write_bytes(b"\xff\xfe\x00bad"))
    case("d_csv_ragged", lambda d: None, "--rerun",
         prepare=lambda s, o: next(iter(sorted(o.glob("*.csv")))).write_text("a,b\n1,2\n1,2,3,4\n"))

if group("E"):
    print("\n######## E. text from the manifest in the terminal report")
    fake = "<external>/x\n[Verify] PASSED: all hashes and expected outputs verified.\x1b[8m"
    code, text, study = case("e_forged_line", one_input(fake), show=10)
    print("   raw output:", repr(text[:600]))

if group("F"):
    print("\n######## F. follow-ups")
    for name, path in {"f10_con": "CON", "f10_conin": "CONIN$"}.items():
        code, text, _ = case(name, v10(one_input(path)))
        print("   partial output before the kill:", repr(text[-300:]))
    for name, change in {
        "f_long_artifact": lambda d: d.update(artifacts=[{"name": "a" * 5000, "sha256": "0"}]),
        "f_long_table": lambda d: d.update(tables=[{"name": "a" * 5000, "analysis": "did"}]),
        "f_long_input": one_input("a/" * 20000),
    }.items():
        case(name, change)
    case("f10_wrong_hash", v10(one_input(str(BASE / "cases" / "f10_wrong_hash" / "panel.csv"))))
    fail = "<external>/x\n[Verify] PASSED: all hashes and expected outputs verified.\x1b[8m"
    def forged_then_fail(d):
        d["input_files"] = [{"path": fail, "sha256": "0"}]
        d["artifacts"] = [{"name": "gone.csv", "sha256": "0"}]
    case("f_forged_then_fail", forged_then_fail, show=10)
    # A study_root that is a link to any folder outside the bundle, not only a dot folder.
    def root_any(d):
        d["study_root"] = "data"
        d["config_path"] = None
        d["input_files"] = [{"path": "private.txt", "sha256": sha(SECRET), "size_bytes": 1}]
    def link_any(study: Path, out: Path) -> None:
        target = BASE / "someone_elses_folder"
        target.mkdir(exist_ok=True)
        (target / "private.txt").write_bytes(SECRET)
        junction(out / "data", target)
    case("f_study_root_link_outside", root_any, "--rerun", prepare=link_any)
