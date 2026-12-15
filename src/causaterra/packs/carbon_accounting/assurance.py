"""
causaterra.packs.carbon_accounting.assurance
Assurance indicators from free-text assurance level and provider fields:
reasonable vs limited assurance, Big 4 vs engineering / certification providers.

`match="substring"` (default) flags any text containing a listed name. It is simple but
loose: "ey" also matches "survey" or "key", and "erm" matches "germany". `match="word"`
uses word-boundary patterns that avoid those false positives; results then differ from
the substring rule wherever such text occurs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd

SUBSTRING_PATTERNS: dict[str, str] = {
    "Assur_Reasonable": r"reasonable|high",
    "Assur_Limited": r"limited|moderate",
    "Assur_Big4": r"pwc|pricewaterhouse|deloitte|ey|ernst|kpmg",
    "Assur_Engineering": r"dnv|bureau veritas|sgs|tuv|erm|lloyd|apex|lrqa",
}

WORD_PATTERNS: dict[str, str] = {
    "Assur_Reasonable": r"\breasonable\b|\bhigh\b",
    "Assur_Limited": r"\blimited\b|\bmoderate\b",
    "Assur_Big4": r"\bpwc\b|\bpricewaterhouse|\bdeloitte\b|\bey\b|\bernst\b|\bkpmg\b",
    "Assur_Engineering": r"\bdnv\b|\bbureau veritas\b|\bsgs\b|\bt[uü]v\b|\berm\b|\blloyd'?s\b|\bapex\b|\blrqa\b",
}

LEVEL_FLAGS = ("Assur_Reasonable", "Assur_Limited")
PROVIDER_FLAGS = ("Assur_Big4", "Assur_Engineering")


def assurance_indicators(
    panel: pd.DataFrame,
    *,
    level_col: str = "assur_level",
    provider_col: str = "assur_provider",
    match: str = "substring",
    patterns: Mapping[str, str] | None = None,
    also_from: Mapping[str, Sequence[str]] | None = None,
) -> pd.DataFrame:
    """
    Add 0/1 columns Assur_Reasonable, Assur_Limited (from `level_col`) and Assur_Big4,
    Assur_Engineering (from `provider_col`), matching lower-cased text against regex
    patterns. `patterns` overrides individual flags' patterns.

    `also_from` maps a flag to extra 0/1 columns from other sources (e.g. flags parsed
    from reports); the flag becomes 1 wherever any of them is 1. Missing columns are ignored.
    """
    if match not in ("substring", "word"):
        raise ValueError(f"match must be 'substring' or 'word', got {match!r}")
    pats = dict(SUBSTRING_PATTERNS if match == "substring" else WORD_PATTERNS)
    if patterns:
        unknown = set(patterns) - set(pats)
        if unknown:
            raise ValueError(f"Unknown assurance flags {sorted(unknown)}; expected {sorted(pats)}")
        pats.update(patterns)

    out = panel.copy()
    level = out[level_col].astype(str).str.lower()
    provider = out[provider_col].astype(str).str.lower()
    for flag in LEVEL_FLAGS:
        out[flag] = level.str.contains(pats[flag], na=False).astype(int)
    for flag in PROVIDER_FLAGS:
        out[flag] = provider.str.contains(pats[flag], na=False).astype(int)

    for flag, sources in (also_from or {}).items():
        if flag not in pats:
            raise ValueError(f"also_from names unknown flag {flag!r}")
        for src in sources:
            if src in out.columns:
                out[flag] = np.maximum(out[flag], out[src].fillna(0).astype(int))
    return out


__all__ = ["SUBSTRING_PATTERNS", "WORD_PATTERNS", "assurance_indicators"]
