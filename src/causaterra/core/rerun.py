"""
causaterra.core.rerun
Recompute a run's tables from its recorded spec and panel, and compare them with the ones
on disk. The manifest may come from someone else: the spec is read by `StudySpec`, analyses
are looked up by registered name, adapters are refused and the recorded command is never
executed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from causaterra.core.manifest import IN_MEMORY, RunManifest, _Check, _pkg_version, sha256_file
from causaterra.core.spec import StudySpec
from causaterra.core.study import Study

# Tolerances, shared with the golden tests.
RTOL = 1e-9
# Values that are numerically zero (e.g. IV first-stage residual moments) differ
# by ~1e-12 across BLAS/LAPACK builds, so the absolute floor is 1e-10.
ATOL = 1e-10
# Iterative estimators (Heckman MLE) converge only to the optimiser's own
# tolerance, so they cannot reproduce to 1e-9 across scipy/numpy builds.
ITERATIVE_ANALYSES = frozenset({"heckman"})
ITERATIVE_RTOL = 1e-5  # matches scipy BFGS default gtol=1e-5 in the probit stage
# t = coef/se (and p_asym derived from it) for a numerically-zero coefficient (se floored at 1e-8) is pure
# noise whose sign flips between BLAS builds; allow an absolute slack there.
T_STAT_ATOL = 1e-3
NOISE_DERIVED_COLS = frozenset({"t_stat", "p_asym"})  # p_asym ~ 1 whenever t ~ 0


def compare_tables(name: str, analysis: str, recorded: pd.DataFrame, computed: pd.DataFrame) -> list[str]:
    """What differs between a recorded table and the recomputed one; empty when they agree."""
    if list(recorded.columns) != list(computed.columns):
        return [f"Table {name}: the columns differ."]
    if len(recorded) != len(computed):
        return [f"Table {name}: {len(recorded)} rows recorded, {len(computed)} recomputed."]

    rtol = ITERATIVE_RTOL if analysis in ITERATIVE_ANALYSES else RTOL
    differences = []
    for column in recorded.columns:
        expected, actual = recorded[column], computed[column]
        if pd.api.types.is_numeric_dtype(expected) and pd.api.types.is_numeric_dtype(actual):
            e, a = expected.to_numpy(dtype=float), actual.to_numpy(dtype=float)
            atol = T_STAT_ATOL if column in NOISE_DERIVED_COLS else ATOL
            apart = ~np.isclose(a, e, rtol=rtol, atol=atol, equal_nan=True)
            if apart.any():
                largest = np.max(np.abs(a[apart] - e[apart]))  # nan when one side is missing
                size = "a value is missing on one side" if np.isnan(largest) else f"by up to {largest:.2g}"
                differences.append(f"Table {name}, column {column}: differs, {size}.")
        elif expected.fillna("<NA>").astype(str).tolist() != actual.fillna("<NA>").astype(str).tolist():
            differences.append(f"Table {name}, column {column}: the text differs.")
    return differences


def _read(path: Path) -> pd.DataFrame:
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _version_differences(manifest: RunManifest) -> list[str]:
    recorded: dict[str, Any] = {**manifest.environment, **manifest.packages}
    differences = []
    for name, version in sorted(recorded.items()):
        if version is None:
            continue
        try:
            installed = _pkg_version(name)
        except ValueError:  # not a distribution name
            installed = None
        if installed != version:
            differences.append(f"{name}: recorded {version}, installed {installed or 'none'}")
    return differences


def _panel(
    manifest: RunManifest, check: _Check, root: str | Path | None, home: str | Path | None, panel: str | Path | None
) -> Path | None:
    """The file to run on, accepted only when its hash is the recorded one."""
    record = manifest.input_files[0]
    if panel is not None:
        path = Path(panel)
    else:
        check.locate(manifest, root, home)
        found, reason = check._find(record.get("path"), "panel path")
        if found is None or not found.is_file():
            why = reason or "it is not there"
            check.errors.append(f"Not re-run: the panel {record.get('path')} cannot be located ({why}); pass --panel.")
            return None
        path = found
    if not path.is_file() or sha256_file(path) != record.get("sha256"):
        check.errors.append(f"Not re-run: {path.name} is not the recorded panel (its SHA-256 differs).")
        return None
    return path


def rerun(
    manifest_path: str | Path,
    *,
    root: str | Path | None = None,
    home: str | Path | None = None,
    panel: str | Path | None = None,
) -> dict[str, Any]:
    """
    Recompute the recorded tables. Returns `errors`, `warnings` and `tables_compared`.
    Call it only for a manifest that `RunManifest.verify` did not refuse in any part.
    """
    mpath = Path(manifest_path)
    manifest = RunManifest.load(mpath)
    check = _Check(mpath.parent, manifest.schema_version)
    compared = 0

    def report() -> dict[str, Any]:
        return {"errors": check.errors, "warnings": check.warnings, "tables_compared": compared}

    if manifest.schema_version != "1.1":
        check.errors.append("Not re-run: it needs a schema_version 1.1 manifest.")
    elif manifest.spec.get("adapters"):
        check.errors.append("Not re-run: the study uses adapters, whose inputs are not recorded.")
    elif not manifest.input_files:
        check.errors.append("Not re-run: the manifest records no panel.")
    elif manifest.input_files[0].get("path") == IN_MEMORY:
        check.errors.append("Not re-run: the panel was passed in memory and has no file.")
    if check.errors:
        return report()

    path = _panel(manifest, check, root, home, panel)
    if path is None:
        return report()

    # Settings that name files of the sender's choosing are not used.
    settings = {k: v for k, v in manifest.spec.items() if k not in ("config_path", "panel_path", "out_dir", "extract")}
    check.warnings += _version_differences(manifest)
    try:
        result = Study(StudySpec.from_dict(settings)).run(panel_path=path)
    except Exception as exc:  # whatever the sender's spec raises is a failed re-run, not a crash
        check.errors.append(
            f"Re-run failed (manifest written by CausaTerra {manifest.package_version}): "
            f"{type(exc).__name__}: {exc}"
        )
        return report()

    recorded = {str(t.get("name")): str(t.get("analysis")) for t in manifest.tables}
    # The tolerance follows the analysis that ran now, not the label the sender wrote.
    ran = {t["name"]: t["analysis"] for t in result.manifest.tables}
    for name in sorted(set(result.tables) - set(recorded)):
        check.errors.append(f"The re-run produced a table that was not recorded: {name}")
    for name, analysis in recorded.items():
        if name not in result.tables:
            check.errors.append(f"The re-run did not produce the recorded table {name}")
            continue
        file = check._output(name, ".csv")
        if file is None:
            continue  # reported by verify
        if not file.is_file():
            check.errors.append(f"Table {name}: no recorded CSV file to compare with.")
            continue
        if analysis != ran[name]:
            check.errors.append(f"Table {name}: recorded as {analysis!r}, recomputed by {ran[name]!r}.")
        try:
            saved = _read(file)
        except (OSError, ValueError) as exc:
            check.errors.append(f"Table {name}: the recorded CSV file cannot be read ({type(exc).__name__}).")
            continue
        check.errors += compare_tables(name, ran[name], saved, result.tables[name])
        compared += 1
    if not compared and not check.errors:
        check.errors.append("Not verified: the re-run produced no table to compare.")
    return report()
