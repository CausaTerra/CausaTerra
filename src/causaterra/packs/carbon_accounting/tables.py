"""
causaterra.packs.carbon_accounting.tables
The `carbon_accounting` preset: a standard table set for staggered carbon-disclosure
mandates. Add a table by appending an analysis entry in `entries()` (and an option in
DEFAULTS for any column it needs).

The preset expands to analysis entries: descriptives, coverage, a stacked DiD with a
heterogeneity interaction, an event study, matching and weighting robustness, moderation,
placebo and leave-one-out checks, a Heckman selection correction, and lead-lag and 2SLS
regressions of market outcomes on the carbon measurement wedge. Every column it uses is
an option with a carbon-accounting default, so a study can override any of them.

The golden-file test (tests/test_golden.py) locks the numbers to 1e-9.
"""

from __future__ import annotations

from typing import Any

DEFAULTS: dict[str, Any] = {
    "outcomes": ["CMW", "Delta_S3", "SpendShare_base", "CAR"],
    "event_study_outcomes": ["CMW", "Delta_S3", "SpendShare_base"],
    "market_outcomes": ["CoE_EP_proxy_t1", "TobinsQ_t1", "EqVol_t1"],
    "moderators": ["Assur_Reasonable", "Assur_Limited", "Assur_Engineering", "Assur_Big4", "upstream_hhi"],
    "heterogeneity": "HighPhysCarbon_ex_ante",
    "heterogeneity_label": "HighPhys",
    "descriptive_columns": [
        "CMW", "Delta_S3", "SpendShare_base", "CAR", "S1_tco2e", "S3_disclosed_matched",
        "S3_physical_matched", "ln_Assets", "roa", "leverage", "tobins_q",
    ],
    "coverage_counts": {"cmw_obs": "CMW", "spendshare_obs": "SpendShare_base", "car_obs": "CAR"},
    "balance_covariates": ["ln_Assets", "roa", "leverage"],
    "pretrend_leads": [-3, -2],
    "placebo_shifts": None,  # 2 .. pre_window - 1
    "selection_col": "S3_disclosed_matched",
    "selection_outcomes": ["CMW", "Delta_S3"],
    "exposure": "CMW",
    "shock": "Shock_t1",
    "market_exog": ["ln_Assets", "roa", "leverage", "capex_intensity"],
    "market_years": [2019, 2025],
    "iv_endog": ["CMW"],
    "iv_instruments": ["z_bartik_iv"],
}
OPTIONS = frozenset(DEFAULTS)


def resolve_options(options: dict[str, Any] | None = None) -> dict[str, Any]:
    """Defaults overridden by `options`. A custom heterogeneity column is labelled by its own name."""
    opts = dict(options or {})
    unknown = set(opts) - OPTIONS
    if unknown:
        raise ValueError(f"Preset 'carbon_accounting' does not accept {sorted(unknown)}; accepted: {sorted(OPTIONS)}.")
    if "heterogeneity" in opts and "heterogeneity_label" not in opts:
        opts["heterogeneity_label"] = opts["heterogeneity"]
    return {**DEFAULTS, **opts}


def entries(options: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Analysis entries for this preset."""
    o = resolve_options(options)
    outcomes = list(o["outcomes"])
    ev = [o["event_study_outcomes"]] if isinstance(o["event_study_outcomes"], str) else list(o["event_study_outcomes"])
    primary = ev[0] if ev else o["exposure"]
    market = list(o["market_outcomes"])
    het = {"heterogeneity": o["heterogeneity"], "heterogeneity_label": o["heterogeneity_label"]} if o["heterogeneity"] else {}
    # Only the main DiD outcomes are strict; other columns are used when present.
    lenient = {"lenient": True}

    return [
        {"name": "descriptives", "table": "descriptive_stats", **lenient,
         "columns": list(o["descriptive_columns"]) + [c for c in outcomes if c not in o["descriptive_columns"]]},
        {"name": "coverage", "table": "coverage", "by": "jurisdiction", **lenient,
         "count_cols": dict(o["coverage_counts"]), "binding_count_name": "regime2_obs"},
        {"name": "did", "table": "stacked_did", "outcomes": outcomes, **het},
        {"name": "event_study", "table": "event_study", "outcomes": ev, **lenient,
         "pretrend_leads": list(o["pretrend_leads"]), "primary_outcome": primary, "primary_table": "event_study_primary"},
        {"name": "psm", "table": "psm_robustness", "outcomes": outcomes,
         "covariates": list(o["balance_covariates"]), "caliper": 0.10, **het, **lenient},
        {"name": "moderation", "table": "moderation", "outcome": primary,
         "moderators": list(o["moderators"]), **lenient},
        {"name": "eb_balance", "table": "eb_robustness", "balance_table": "eb_balance",
         "outcomes": outcomes, "covariates": list(o["balance_covariates"]), **het, **lenient},
        {"name": "placebo_loo", "table": "placebo_loo", "outcome": primary, "shifts": None if o["placebo_shifts"] is None else list(o["placebo_shifts"]),
         "loo_col": "jurisdiction", "loo_max_boot": 199, **het, **lenient},
        {"name": "heckman", "table": "heckman", "outcomes": list(o["selection_outcomes"]),
         "selection_col": o["selection_col"], **het, **lenient},
        # Market regressions need the stacked panel too, so the whole set stops when it is empty.
        {"name": "leadlag", "table": "leadlag", "outcomes": market, "exposure": o["exposure"], "shock": o["shock"],
         "exog": list(o["market_exog"]), "year_range": list(o["market_years"]), "requires_stacked": True, **lenient},
        {"name": "iv", "table": "iv_2sls", "outcomes": market,
         "endog": list(o["iv_endog"]), "instruments": list(o["iv_instruments"]), "exog": list(o["market_exog"]),
         "require": [o["shock"], o["exposure"]], "year_range": list(o["market_years"]),
         "requires_stacked": True, **lenient},
    ]
