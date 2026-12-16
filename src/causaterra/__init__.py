"""
causaterra
Reusable framework for causal and life-cycle sustainability research in four fields:
carbon accounting, climate, GreenOps and LCSA.
"""

from __future__ import annotations

from causaterra import adapters, analyses, cli, core, econometrics, packs, plugins, reporting, warehouse
from causaterra.core import (
    DataMeta,
    DesignSpec,
    EntityCrosswalk,
    RollupRule,
    RunManifest,
    Study,
    StudyResult,
    StudySpec,
    evaluate_deposit_verdict,
    rollup_panel,
    split_public_deposit,
    verify_public_deposit,
)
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
    shared_input_lineage,
    transitive_inputs,
)
from causaterra.packs.carbon_accounting import compute_cmw
from causaterra.plugins import BaseDataAdapter, get_adapter, list_adapters, register_adapter
from causaterra.reporting import ReportBundle

__version__ = "0.1.1"
from causaterra.core.units import UnitError, convert_units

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
    "warehouse",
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
    "DataMeta",
    "DesignSpec",
    "EntityCrosswalk",
    "ReportBundle",
    "RollupRule",
    "RunManifest",
    "Study",
    "StudyResult",
    "StudySpec",
    "evaluate_deposit_verdict",
    "get_adapter",
    "list_adapters",
    "register_adapter",
    "rollup_panel",
    "UnitError",
    "convert_units",
    "split_public_deposit",
    "verify_public_deposit",
    # Metric registry
    "Metric",
    "MetricInputError",
    "compute_metrics",
    "get_metric",
    "list_metrics",
    "register_metric",
    "resolve_metrics",
    "shared_input_lineage",
    "transitive_inputs",
]
