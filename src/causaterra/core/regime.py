"""
causaterra.core.regime
Code a regulatory regime (treatment state) per unit-year from a rule table, so a study
keeps its jurisdiction schedule as data rather than code.

Each rule says: in `jurisdiction`, for units whose cohort label contains `cohort_contains`
(any unit when empty), years `start`..`end` (open-ended when `end` is empty) are in state
`regime`. A unit-year takes the highest regime among the rules it matches, else `default`.

    rules = [
        {"jurisdiction": "Freedonia", "cohort_contains": "2026", "start": 2026, "regime": 2},
        {"jurisdiction": "Freedonia", "cohort_contains": "2026", "start": 2024, "end": 2025, "regime": 1},
    ]
    panel["Regime"] = code_regime(panel, rules)
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class RegimeRule:
    jurisdiction: str
    regime: int
    start: int
    end: int | None = None
    cohort_contains: str | None = None

    @classmethod
    def from_mapping(cls, row: Mapping) -> RegimeRule:
        def _blank(v) -> bool:
            return v is None or (isinstance(v, float) and np.isnan(v)) or (isinstance(v, str) and not v.strip())

        unknown = set(row) - {"jurisdiction", "regime", "start", "end", "cohort_contains"}
        if unknown:
            raise ValueError(f"Unknown regime rule keys {sorted(unknown)}")
        return cls(
            jurisdiction=str(row["jurisdiction"]),
            regime=int(row["regime"]),
            start=int(row["start"]),
            end=None if _blank(row.get("end")) else int(row["end"]),
            cohort_contains=None if _blank(row.get("cohort_contains")) else _label(row["cohort_contains"]),
        )


def _label(v) -> str:
    # A numeric label read from a table (2024.0) means the text "2024".
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def read_regime_rules(path: str | Path) -> pd.DataFrame:
    """Read a rule table from CSV, keeping cohort labels as text."""
    return pd.read_csv(path, dtype={"jurisdiction": str, "cohort_contains": str})


def _as_rules(rules: str | Path | pd.DataFrame | Iterable[RegimeRule | Mapping]) -> list[RegimeRule]:
    if isinstance(rules, (str, Path)):
        rules = read_regime_rules(rules)
    if isinstance(rules, pd.DataFrame):
        rules = rules.to_dict("records")
    return [r if isinstance(r, RegimeRule) else RegimeRule.from_mapping(r) for r in rules]


def code_regime(
    panel: pd.DataFrame,
    rules: str | Path | pd.DataFrame | Iterable[RegimeRule | Mapping],
    *,
    jurisdiction_col: str = "jurisdiction",
    time_col: str = "year",
    cohort_col: str = "cohort_role",
    default: int = 0,
) -> pd.Series:
    """Regime per row of `panel`: the highest matching rule's regime, else `default`."""
    rule_list = _as_rules(rules)
    juris = panel[jurisdiction_col]
    year = pd.to_numeric(panel[time_col])
    needs_cohort = any(r.cohort_contains for r in rule_list)
    if needs_cohort and cohort_col not in panel.columns:
        raise KeyError(f"Regime rules match on cohort labels but the panel has no {cohort_col!r} column.")
    cohort = panel[cohort_col].astype(str) if needs_cohort else None

    out = np.full(len(panel), default, dtype=int)
    for rule in rule_list:
        hit = (juris == rule.jurisdiction) & (year >= rule.start)
        if rule.end is not None:
            hit &= year <= rule.end
        if rule.cohort_contains:
            hit &= cohort.str.contains(rule.cohort_contains, regex=False)
        out = np.where(hit.to_numpy(), np.maximum(out, rule.regime), out)
    return pd.Series(out, index=panel.index, name="Regime")


__all__ = ["RegimeRule", "code_regime", "read_regime_rules"]
