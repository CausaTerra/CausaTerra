"""Names taken from a spec must not reach outside the folder a run writes to."""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import causaterra as ct

SENTINEL = "sentinel"
# (analysis, parameter that becomes a file name)
NAME_PARAMS = [
    ("coverage", "table"),
    ("event_study", "table"),
    ("event_study", "primary_table"),
    ("event_study", "figure"),
    ("eb_balance", "table"),
    ("eb_balance", "balance_table"),
]
ENTRY_DEFAULTS = {
    "coverage": {},
    "event_study": {"outcomes": ["y"]},
    "eb_balance": {"outcomes": ["y"], "covariates": ["x"]},
}


def _panel() -> pd.DataFrame:
    rng = np.random.default_rng(7)
    rows = []
    for i in range(36):
        jur = i % 6
        cohort = 2024 if jur < 2 else (2025 if jur < 4 else None)
        for year in range(2020, 2027):
            regime = 2 if cohort is not None and year >= cohort else 0
            rows.append(
                {
                    "ticker": f"F{i:02d}",
                    "year": year,
                    "jurisdiction": f"J{jur}",
                    "sector": f"S{i % 3}",
                    "Regime": regime,
                    "x": float(rng.normal()),
                    "y": float(0.2 * (regime == 2) + rng.normal(0, 0.1)),
                }
            )
    return pd.DataFrame(rows)


def _run(analysis: str, **names: str):
    entry = {"name": analysis, **ENTRY_DEFAULTS[analysis], **names}
    return ct.Study(ct.StudySpec(analyses=[entry], reps=9)).run(_panel())


@pytest.fixture
def victim(tmp_path, monkeypatch) -> Path:
    """
    A path stem with a sentinel file for every extension a run writes. Temporary folders are
    created two levels below `tmp_path`, so `../../victim` from a run's folder names it too.
    """
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    for ext in (".csv", ".md", ".tex", ".pdf", ".png"):
        (tmp_path / f"victim{ext}").write_text(SENTINEL, encoding="utf-8")
    return tmp_path / "victim"


def _assert_untouched(victim: Path) -> None:
    for path in sorted(victim.parent.glob("victim.*")):
        assert path.read_bytes() == SENTINEL.encode(), f"{path.name} was overwritten"


@pytest.mark.parametrize("form", ["absolute", "traversal"])
@pytest.mark.parametrize("analysis,param", NAME_PARAMS)
def test_spec_name_cannot_write_outside_the_run_folder(victim, analysis, param, form):
    name = str(victim) if form == "absolute" else "../../victim"
    with pytest.raises(ValueError, match="plain file name"):
        _run(analysis, **{param: name})
    _assert_untouched(victim)


@pytest.mark.parametrize("name", ["", ".", "..", ".env", "sub/x", "sub\\x", "/x", "\\x", "C:x", "x:stream"])
def test_names_that_are_not_plain_are_refused(tmp_path, name):
    from causaterra.analyses.base import Table, write_table
    from causaterra.econometrics import plot_event_study

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ValueError, match="plain file name"):
        write_table(Table(name, pd.DataFrame({"a": [1]})), out_dir)
    with pytest.raises(ValueError, match="plain file name"):
        plot_event_study(pd.DataFrame({"term": []}), out_dir, outcome="y", filename_stem=name)
    assert list(out_dir.iterdir()) == []


def test_ordinary_names_still_write(victim):
    result = _run("event_study", table="Leads and lags v1.2", figure="fig-1_é")
    assert list(result.tables) == ["Leads and lags v1.2"]
    assert {"fig-1_é.pdf", "fig-1_é.png"} <= set(result.figures)
    _assert_untouched(victim)
