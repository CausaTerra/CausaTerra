"""
causaterra.core.metrics
Metric registry: every derived variable a domain pack computes is declared here with its
inputs, outputs, pillar, unit of analysis, frequency, units and sign direction.

The registry lets the core stay field-agnostic:
- a Study asks for columns (outcomes, controls, ...); the registry finds the metrics that
  produce them and the raw inputs those metrics need;
- schema validation follows what the study requests, instead of a fixed column list;
- `direction` lets cross-pillar tests harmonise signs (+1 higher is better, -1 higher is
  worse, 0 not ordered).

Packs register metrics on import (`causaterra.packs.*`). Third-party packages can add
metrics through the `causaterra.metrics` entry-point group (a module or callable that
registers on load).
"""

from __future__ import annotations

import importlib.metadata
from dataclasses import dataclass, field
from typing import Callable, Iterable

import pandas as pd

MetricFunc = Callable[[pd.DataFrame], pd.DataFrame]

VALID_PILLARS = frozenset({"carbon_accounting", "climate", "greenops", "lcsa", "general"})
VALID_MEASUREMENT_BASIS = frozenset(
    {"physical", "spend_scaled", "hybrid", "financial", "score", "unspecified"}
)


class MetricInputError(ValueError):
    """A required metric cannot be computed because its input columns are missing."""


@dataclass(frozen=True)
class Metric:
    """Declaration of a derived variable (or a group computed together)."""

    name: str
    pillar: str
    func: MetricFunc
    requires: tuple[str, ...]
    produces: tuple[str, ...]
    optional: tuple[str, ...] = ()
    unit_key: str = "unit"
    frequency: str = "year"
    direction: dict[str, int] = field(default_factory=dict)
    units: dict[str, str] = field(default_factory=dict)
    measurement_basis: str = "unspecified"
    description: str = ""

    def missing_inputs(self, df: pd.DataFrame) -> list[str]:
        return [c for c in self.requires if c not in df.columns]

    def is_provided(self, df: pd.DataFrame) -> bool:
        """True if the panel already carries every column this metric produces."""
        return all(c in df.columns for c in self.produces)


def _first_doc_line(func: Callable) -> str:
    lines = (func.__doc__ or "").strip().splitlines()
    return lines[0] if lines else ""


_METRICS: dict[str, Metric] = {}
_BY_COLUMN: dict[str, str] = {}
_LOADED = False


def register_metric(
    name: str,
    *,
    pillar: str,
    requires: Iterable[str],
    produces: Iterable[str],
    optional: Iterable[str] = (),
    unit_key: str = "unit",
    frequency: str = "year",
    direction: dict[str, int] | int | None = None,
    units: dict[str, str] | None = None,
    measurement_basis: str = "unspecified",
    description: str = "",
) -> Callable[[MetricFunc], MetricFunc]:
    """Decorator registering `func(df) -> df` as metric `name`; returns `func` unchanged."""
    key = name.strip()
    if not key:
        raise ValueError("Metric name must be a non-empty string.")
    if pillar not in VALID_PILLARS:
        raise ValueError(f"Unknown pillar '{pillar}'; allowed: {sorted(VALID_PILLARS)}.")
    if measurement_basis not in VALID_MEASUREMENT_BASIS:
        raise ValueError(
            f"Metric '{key}': unknown measurement_basis '{measurement_basis}'; "
            f"allowed: {sorted(VALID_MEASUREMENT_BASIS)}."
        )
    produces_t = tuple(produces)
    if not produces_t:
        raise ValueError(f"Metric '{key}' must produce at least one column.")
    if isinstance(direction, int):
        direction_map = {c: direction for c in produces_t}
    else:
        direction_map = dict(direction or {})
    bad = {c: d for c, d in direction_map.items() if d not in (-1, 0, 1)}
    if bad:
        raise ValueError(f"Metric '{key}': direction values must be -1, 0 or +1, got {bad}.")

    def _decorator(func: MetricFunc) -> MetricFunc:
        metric = Metric(
            name=key,
            pillar=pillar,
            func=func,
            requires=tuple(requires),
            produces=produces_t,
            optional=tuple(optional),
            unit_key=unit_key,
            frequency=frequency,
            direction=direction_map,
            units=dict(units or {}),
            measurement_basis=measurement_basis,
            description=description or _first_doc_line(func),
        )
        for col in produces_t:
            owner = _BY_COLUMN.get(col)
            if owner is not None and owner != key:
                raise ValueError(f"Column '{col}' is already produced by metric '{owner}'.")
        _METRICS[key] = metric
        for col in produces_t:
            _BY_COLUMN[col] = key
        return func

    return _decorator


def _ensure_loaded() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    import causaterra.packs  # noqa: F401  (built-in packs register on import)

    for ep in importlib.metadata.entry_points(group="causaterra.metrics"):
        try:
            loaded = ep.load()
            if callable(loaded):
                loaded()
        except Exception:
            # Never break core imports because an optional third-party pack fails to load.
            continue


def get_metric(name: str) -> Metric:
    _ensure_loaded()
    if name not in _METRICS:
        raise KeyError(f"Unknown metric '{name}'. Registered: {sorted(_METRICS)}")
    return _METRICS[name]


def list_metrics(pillar: str | None = None) -> list[str]:
    _ensure_loaded()
    return sorted(k for k, m in _METRICS.items() if pillar is None or m.pillar == pillar)


def metric_for_column(column: str) -> Metric | None:
    """Return the metric that produces `column`, or None for a raw panel column."""
    _ensure_loaded()
    key = _BY_COLUMN.get(column)
    return _METRICS[key] if key else None


def resolve_metrics(names_or_columns: Iterable[str]) -> list[Metric]:
    """
    Map metric names and/or produced column names to metrics, de-duplicated, keeping
    first-seen order. Raw columns (no producing metric) are ignored.
    """
    _ensure_loaded()
    out: list[Metric] = []
    seen: set[str] = set()
    for item in names_or_columns:
        metric = _METRICS.get(item) or metric_for_column(item)
        if metric is not None and metric.name not in seen:
            seen.add(metric.name)
            out.append(metric)
    return out


def compute_metrics(
    df: pd.DataFrame,
    metrics: Iterable[Metric],
    *,
    lenient: Iterable[str] = (),
) -> tuple[pd.DataFrame, dict[str, str]]:
    """
    Compute `metrics` on `df` in order and return `(df, status)`.

    For each metric:
    - all inputs present -> computed (overwrites any panel columns of the same name);
    - inputs missing, outputs already in the panel -> "provided" (panel values kept);
    - inputs missing, metric name in `lenient` -> "skipped" (e.g. an optional control);
    - otherwise -> MetricInputError naming the missing inputs.
    """
    lenient_set = set(lenient)
    status: dict[str, str] = {}
    out = df
    for metric in metrics:
        missing = metric.missing_inputs(out)
        if not missing:
            out = metric.func(out)
            status[metric.name] = "computed"
        elif metric.is_provided(out):
            status[metric.name] = "provided"
        elif metric.name in lenient_set:
            status[metric.name] = "skipped"
        else:
            raise MetricInputError(
                f"Metric '{metric.name}' ({metric.pillar}) needs columns {missing} to produce "
                f"{list(metric.produces)}; add them to the panel or supply the outputs directly."
            )
    return out, status


def required_inputs(metrics: Iterable[Metric]) -> list[str]:
    """Union of input columns needed by `metrics`, in first-seen order."""
    cols: list[str] = []
    for m in metrics:
        for c in m.requires:
            if c not in cols:
                cols.append(c)
    return cols


def transitive_inputs(name_or_column: str) -> set[str]:
    """
    Return all upstream input columns required (directly or transitively through chained
    registered metrics) to produce `name_or_column`.
    """
    _ensure_loaded()
    visited_metrics: set[str] = set()
    inputs: set[str] = set()

    def _walk(item: str) -> None:
        m = _METRICS.get(item) or metric_for_column(item)
        if m is None:
            inputs.add(item)
            return
        if m.name in visited_metrics:
            return
        visited_metrics.add(m.name)
        for req in m.requires:
            inputs.add(req)
            up = metric_for_column(req)
            if up is not None:
                _walk(up.name)

    _walk(name_or_column)
    return inputs


def shared_input_lineage(outcomes: Iterable[str]) -> dict[str, dict | list | bool]:
    """
    Inspect `outcomes` for shared upstream inputs and spend-scaled common-driver risk
    (operationalizing the spurious EEIO trade-off guardrail).
    """
    _ensure_loaded()
    out_list = list(dict.fromkeys(outcomes))
    per_outcome: dict[str, dict[str, object]] = {}
    for col in out_list:
        m = _METRICS.get(col) or metric_for_column(col)
        per_outcome[col] = {
            "metric": m.name if m else None,
            "pillar": m.pillar if m else "raw",
            "measurement_basis": m.measurement_basis if m else "unspecified",
            "inputs": sorted(transitive_inputs(col)),
        }

    shared_inputs: dict[str, list[str]] = {}
    for col, info in per_outcome.items():
        for inp in info["inputs"]:  # type: ignore[union-attr]
            if inp != col:
                shared_inputs.setdefault(str(inp), []).append(col)
    shared_inputs = {k: v for k, v in sorted(shared_inputs.items()) if len(v) >= 2}

    spend_warning = False
    for _, sharing_cols in shared_inputs.items():
        bases = {str(per_outcome[c]["measurement_basis"]) for c in sharing_cols}
        if "spend_scaled" in bases or (len(sharing_cols) >= 2 and bases <= {"spend_scaled", "financial", "hybrid"}):
            spend_warning = True
            break

    return {
        "outcomes": per_outcome,
        "shared_inputs": shared_inputs,
        "shared_driver_warning": spend_warning,
    }
