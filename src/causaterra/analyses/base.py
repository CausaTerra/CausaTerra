"""
causaterra.analyses.base
Analysis registry, run context and table writer.

An *analysis* is a reusable table builder: a function that takes an `AnalysisContext`
(the panel, the cohort-stacked panel, clustering and bootstrap settings) plus its own
parameters, and returns one or more `Table`s. Studies list analyses by name in
`StudySpec.analyses`, or expand a named preset (`causaterra.analyses.presets`).
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pandas as pd


@dataclass
class Table:
    """One output table: written to `<out_dir>/<name>.csv`."""

    name: str
    frame: pd.DataFrame
    index: bool = False


@dataclass
class AnalysisContext:
    """Everything an analysis needs besides its own parameters."""

    panel: pd.DataFrame
    stacked: pd.DataFrame
    out_dir: Path
    n_boot: int = 999
    seed: int = 42
    cluster1_col: str = "jurisdiction"
    cluster2_col: str = "ticker"
    bootstrap_col: str = "jurisdiction"
    binding_value: int = 2
    controls: list[str] = field(default_factory=list)

    @classmethod
    def from_spec(cls, spec: Any, panel: pd.DataFrame, stacked: pd.DataFrame, out_dir: Path) -> AnalysisContext:
        """Build a context from a `StudySpec`."""
        return cls(
            panel=panel,
            stacked=stacked,
            out_dir=Path(out_dir),
            n_boot=spec.reps,
            seed=spec.seed,
            cluster1_col=spec.jurisdiction_col,
            cluster2_col=spec.cluster_secondary_col,
            bootstrap_col=spec.bootstrap_cluster_col,
            binding_value=spec.binding_value,
            controls=list(spec.controls),
        )

    def fit_kwargs(self, n_boot: int | None = None) -> dict[str, Any]:
        """Clustering and bootstrap keyword arguments for `fit_twoway_fe_ols`."""
        return {
            "cluster1_col": self.cluster1_col,
            "cluster2_col": self.cluster2_col,
            "bootstrap_col": self.bootstrap_col,
            "n_boot": self.n_boot if n_boot is None else n_boot,
            "seed": self.seed,
        }

    def present_controls(self, frame: pd.DataFrame, controls: list[str] | None = None) -> list[str]:
        """Requested controls (the analysis's own, else the study's) that exist in `frame`."""
        wanted = self.controls if controls is None else controls
        return [c for c in wanted if c in frame.columns]


AnalysisFunc = Callable[..., list[Table]]


@dataclass(frozen=True)
class AnalysisDef:
    name: str
    func: AnalysisFunc
    needs_stacked: bool
    description: str

    @property
    def params(self) -> set[str]:
        sig = inspect.signature(self.func)
        return {p for p in sig.parameters if p != "ctx"}


_REGISTRY: dict[str, AnalysisDef] = {}

# Entry keys handled by the runner itself rather than passed to the analysis:
#   name             registered analysis name
#   requires_stacked skip when the stacked panel is empty (default: the analysis's own need)
#   lenient          resolve every column the entry names leniently (skip metrics whose
#                    inputs are missing) instead of treating its outcomes as required
RUNNER_KEYS = frozenset({"name", "requires_stacked", "lenient"})


def register_analysis(name: str, *, needs_stacked: bool = True) -> Callable[[AnalysisFunc], AnalysisFunc]:
    """Register `func(ctx, **params) -> list[Table]` under `name`."""

    def deco(func: AnalysisFunc) -> AnalysisFunc:
        if name in _REGISTRY and _REGISTRY[name].func is not func:
            raise ValueError(f"Analysis {name!r} is already registered.")
        doc = (inspect.getdoc(func) or "").splitlines()
        _REGISTRY[name] = AnalysisDef(name, func, needs_stacked, doc[0] if doc else "")
        return func

    return deco


def get_analysis(name: str) -> AnalysisDef:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise KeyError(f"Unknown analysis {name!r}; registered: {sorted(_REGISTRY)}") from None


def list_analyses() -> list[str]:
    return sorted(_REGISTRY)


def check_entry(entry: dict[str, Any]) -> None:
    """Validate one `StudySpec.analyses` entry: a known name and only accepted parameters."""
    if not isinstance(entry, dict) or not entry.get("name"):
        raise ValueError(f"Each analysis entry must be a mapping with a 'name'; got {entry!r}.")
    adef = get_analysis(str(entry["name"]))
    unknown = set(entry) - RUNNER_KEYS - adef.params
    if unknown:
        raise ValueError(
            f"Analysis {adef.name!r} does not accept {sorted(unknown)}; accepted: {sorted(adef.params)}."
        )


# Entry parameters that name panel columns. Outcomes are resolved strictly against the
# metric registry; the rest leniently (skipped when their inputs are missing).
OUTCOME_KEYS = ("outcomes", "outcome")
COLUMN_KEYS = (
    "controls", "covariates", "exog", "endog", "instruments", "moderators",
    "exposure", "shock", "columns", "heterogeneity", "selection_col",
)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [str(v) for v in value.values()]
    return [str(v) for v in value]


def entry_columns(entries: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """(required outcome columns, other column references) named by analysis entries."""
    strict: list[str] = []
    lenient: list[str] = []
    for entry in entries:
        outcomes = [c for key in OUTCOME_KEYS for c in _as_list(entry.get(key))]
        others = [c for key in COLUMN_KEYS for c in _as_list(entry.get(key))] + _as_list(entry.get("count_cols"))
        if entry.get("lenient"):
            lenient += outcomes + others
        else:
            strict += outcomes
            lenient += others
    strict = list(dict.fromkeys(strict))
    return strict, [c for c in dict.fromkeys(lenient) if c not in strict]


def required_columns(entries: list[dict[str, Any]]) -> list[str]:
    """Panel columns the entries cannot run without (their heterogeneity columns)."""
    return list(dict.fromkeys(e["heterogeneity"] for e in entries if e.get("heterogeneity")))


def write_table(table: Table, out_dir: Path) -> Path:
    path = out_dir / f"{table.name}.csv"
    table.frame.to_csv(path, index=table.index)
    return path


def run_analyses(ctx: AnalysisContext, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Run each analysis entry in order and write its tables to `ctx.out_dir`.

    Returns one record per written table: {"table", "analysis", "path"}.
    """
    ctx.out_dir.mkdir(parents=True, exist_ok=True)
    written: list[dict[str, Any]] = []
    for raw in entries:
        check_entry(raw)
        entry = dict(raw)
        adef = get_analysis(str(entry.pop("name")))
        requires_stacked = bool(entry.pop("requires_stacked", adef.needs_stacked))
        entry.pop("lenient", None)
        if requires_stacked and ctx.stacked.empty:
            print(f"[Analyses] Stacked panel is empty; skipping {adef.name!r}.")
            continue
        for table in adef.func(ctx, **entry):
            written.append({"table": table.name, "analysis": adef.name, "path": write_table(table, ctx.out_dir)})
    return written
