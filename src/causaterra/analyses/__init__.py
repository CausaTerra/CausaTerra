"""
causaterra.analyses
Reusable table builders. Each analysis is registered by name and listed in
`StudySpec.analyses`, or expanded from a named preset (`StudySpec.preset`).

Registered analyses: descriptives, coverage, did, psm, eb_balance, event_study,
moderation, placebo_loo, heckman, leadlag, iv.
"""

from causaterra.analyses.base import (
    AnalysisContext,
    AnalysisDef,
    Table,
    check_entry,
    get_analysis,
    entry_columns,
    list_analyses,
    register_analysis,
    required_columns,
    run_analyses,
)

# Importing the modules registers their analyses.
from causaterra.analyses import descriptives, did, event_study, leadlag, robustness  # noqa: E402,F401
from causaterra.analyses import presets  # noqa: E402

__all__ = [
    "AnalysisContext",
    "AnalysisDef",
    "Table",
    "check_entry",
    "get_analysis",
    "entry_columns",
    "list_analyses",
    "presets",
    "register_analysis",
    "required_columns",
    "run_analyses",
]
