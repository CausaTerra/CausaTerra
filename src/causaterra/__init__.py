"""
causaterra
Reusable framework for causal and life-cycle sustainability research in four fields:
carbon accounting, climate, GreenOps and LCSA.
"""

from __future__ import annotations

from causaterra import adapters, analyses, cli, core, econometrics, packs, plugins, reporting, warehouse
from causaterra.core import RunManifest, Study, StudyResult, StudySpec
from causaterra.econometrics import (
    build_stacked_panel,
    compute_smd_balance,
    entropy_balance_weights,
    fit_heckman_selection,
    fit_twoway_fe_iv,
    fit_twoway_fe_ols,
    plot_event_study,
    propensity_score_match,
    validate_panel_schema,
    webb_six_point_weights,
    winsorize_series,
)
from causaterra.core.metrics import (
    Metric,
    MetricInputError,
    compute_metrics,
    get_metric,
    list_metrics,
    register_metric,
    resolve_metrics,
)
from causaterra.packs.carbon_accounting import compute_cmw
from causaterra.plugins import BaseDataAdapter, get_adapter, list_adapters, register_adapter
from causaterra.reporting import ReportBundle

__version__ = "0.1.0.dev0"

__all__ = [
    "__version__",
    "adapters",
    "analyses",
    "cli",
    "core",
    "econometrics",
    "packs",
    "plugins",
    "reporting",
    # Low-level functional API
    "build_stacked_panel",
    "compute_cmw",
    "compute_smd_balance",
    "entropy_balance_weights",
    "fit_heckman_selection",
    "fit_twoway_fe_iv",
    "fit_twoway_fe_ols",
    "plot_event_study",
    "propensity_score_match",
    "validate_panel_schema",
    "webb_six_point_weights",
    "winsorize_series",
    # Framework API
    "BaseDataAdapter",
    "ReportBundle",
    "RunManifest",
    "Study",
    "StudyResult",
    "StudySpec",
    "get_adapter",
    "list_adapters",
    "register_adapter",
    # Metric registry
    "Metric",
    "MetricInputError",
    "compute_metrics",
    "get_metric",
    "list_metrics",
    "register_metric",
    "resolve_metrics",
]
