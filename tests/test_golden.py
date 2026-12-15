"""
Golden-file regression test: every change must reproduce the reference tables.

Reference tables live in tests/golden/<case>/ and were produced by
tests/golden/generate_golden.py; they must never be regenerated to make a test pass.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
sys.path.insert(0, str(GOLDEN_DIR))

from generate_golden import CASES, out_dir, run_reference  # noqa: E402

RTOL = 1e-9
# Values that are numerically zero (e.g. IV first-stage residual moments) differ
# by ~1e-12 across BLAS/LAPACK builds, so the absolute floor is 1e-10.
ATOL = 1e-10
# Iterative estimators (Heckman MLE) converge only to the optimiser's own
# tolerance, so they cannot reproduce to 1e-9 across scipy/numpy builds.
ITERATIVE_TABLES = {"heckman"}
ITERATIVE_RTOL = 1e-5  # matches scipy BFGS default gtol=1e-5 in the probit stage
# t = coef/se (and p_asym derived from it) for a numerically-zero coefficient (se floored at 1e-8) is pure
# noise whose sign flips between BLAS builds; allow an absolute slack there.
T_STAT_ATOL = 1e-3
NOISE_DERIVED_COLS = {"t_stat", "p_asym"}  # p_asym ~ 1 whenever t ~ 0

PARAMS = [(case, p) for case in CASES for p in sorted(out_dir(case).glob("*.csv"))]


@pytest.fixture(scope="module")
def current_tables() -> dict[str, dict[str, pd.DataFrame]]:
    return {case: run_reference(case).tables for case in CASES}


@pytest.mark.parametrize("case", list(CASES))
def test_golden_reference_exists(case):
    assert list(out_dir(case).glob("*.csv")), f"No golden tables for {case}; run tests/golden/generate_golden.py."


@pytest.mark.parametrize("case", list(CASES))
def test_same_table_set(case, current_tables):
    assert sorted(current_tables[case]) == sorted(p.stem for p in out_dir(case).glob("*.csv"))


@pytest.mark.parametrize("case,golden_path", PARAMS, ids=[f"{c}-{p.stem}" for c, p in PARAMS])
def test_table_matches_golden(case, golden_path, current_tables):
    name = golden_path.stem
    expected = pd.read_csv(golden_path)
    # Round-trip through CSV so both sides have identical parsing/dtypes.
    actual = pd.read_csv(io.StringIO(current_tables[case][name].to_csv(index=False)))

    assert list(actual.columns) == list(expected.columns), f"{case}/{name}: columns differ"
    assert actual.shape == expected.shape, f"{case}/{name}: shape differs"

    for col in expected.columns:
        e, a = expected[col], actual[col]
        if pd.api.types.is_numeric_dtype(e) and pd.api.types.is_numeric_dtype(a):
            np.testing.assert_allclose(
                a.to_numpy(dtype=float), e.to_numpy(dtype=float),
                rtol=ITERATIVE_RTOL if name in ITERATIVE_TABLES else RTOL,
                atol=T_STAT_ATOL if col in NOISE_DERIVED_COLS else ATOL, equal_nan=True,
                err_msg=f"{case}/{name}.{col} drifted from the reference",
            )
        else:
            assert a.fillna("<NA>").astype(str).tolist() == e.fillna("<NA>").astype(str).tolist(), (
                f"{case}/{name}.{col} drifted from the reference"
            )
