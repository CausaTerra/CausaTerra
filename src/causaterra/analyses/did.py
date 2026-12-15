"""
causaterra.analyses.did
Cohort-stacked difference-in-differences and its matching/weighting robustness variants.

All three analyses share one specification:

    y = b1 Treat x Post [+ b2 Post x H + b3 Treat x Post x H] + controls + mu_{i,c} + lambda_{j,c,t}

where H is an optional heterogeneity column. Without `heterogeneity` the model is the
plain stacked DiD with coefficient `Treat_x_Post`.
"""

from __future__ import annotations

import pandas as pd

from causaterra import econometrics as ec
from causaterra.analyses.base import AnalysisContext, Table, register_analysis


def add_did_terms(st: pd.DataFrame, heterogeneity: str | None, label: str | None) -> list[str]:
    """Add the DiD interaction columns to `st` in place and return their names."""
    st["Treat_x_Post"] = st["Treat"] * st["Post"]
    terms = ["Treat_x_Post"]
    if heterogeneity:
        lab = label or heterogeneity
        st[f"Post_x_{lab}"] = st["Post"] * st[heterogeneity]
        st[f"Treat_x_Post_x_{lab}"] = st["Treat"] * st["Post"] * st[heterogeneity]
        terms += [f"Post_x_{lab}", f"Treat_x_Post_x_{lab}"]
    return terms


def fit_rows(
    ctx: AnalysisContext,
    frame: pd.DataFrame,
    outcomes: list[str],
    x_cols: list[str],
    meta: tuple[str, ...],
    **fit_extra,
) -> list[dict]:
    """Fit `outcome ~ x_cols` for each outcome present in `frame`; one row per term."""
    rows: list[dict] = []
    for outcome in outcomes:
        if outcome not in frame.columns:
            continue
        res = ec.fit_twoway_fe_ols(frame, outcome, x_cols, **ctx.fit_kwargs(), **fit_extra)
        if not res:
            continue
        for term in res["terms"]:
            rows.append({"outcome": outcome, **{k: res[k] for k in meta}, **term})
    return rows


@register_analysis("did")
def did(
    ctx: AnalysisContext,
    *,
    outcomes: list[str],
    heterogeneity: str | None = None,
    heterogeneity_label: str | None = None,
    controls: list[str] | None = None,
    table: str = "did",
) -> list[Table]:
    """Cohort-stacked DiD with optional heterogeneity interaction."""
    st = ctx.stacked.copy()
    x = add_did_terms(st, heterogeneity, heterogeneity_label) + ctx.present_controls(st, controls)
    rows = fit_rows(ctx, st, outcomes, x, ("n_obs", "n_firms", "n_clusters", "r2_within"))
    return [Table(table, pd.DataFrame(rows))]


@register_analysis("psm")
def psm(
    ctx: AnalysisContext,
    *,
    outcomes: list[str],
    covariates: list[str],
    caliper: float = 0.10,
    heterogeneity: str | None = None,
    heterogeneity_label: str | None = None,
    controls: list[str] | None = None,
    table: str = "psm_robustness",
) -> list[Table]:
    """Stacked DiD on a 1:1 nearest-neighbour propensity-score-matched sample."""
    st = ctx.stacked.copy()
    x = add_did_terms(st, heterogeneity, heterogeneity_label) + ctx.present_controls(st, controls)
    covs = [c for c in covariates if c in st.columns]
    if not covs:
        return []
    matched = ec.propensity_score_match(st, "Treat", covs, caliper=caliper)
    if matched.empty:
        return []
    rows = fit_rows(ctx, matched, outcomes, x, ("n_obs", "n_firms", "r2_within"))
    return [Table(table, pd.DataFrame(rows))] if rows else []


@register_analysis("eb_balance")
def eb_balance(
    ctx: AnalysisContext,
    *,
    outcomes: list[str],
    covariates: list[str],
    heterogeneity: str | None = None,
    heterogeneity_label: str | None = None,
    controls: list[str] | None = None,
    table: str = "eb_robustness",
    balance_table: str = "eb_balance",
) -> list[Table]:
    """Entropy-balanced stacked DiD plus the pre/post-weighting SMD balance table."""
    st = ctx.stacked.copy()
    x = add_did_terms(st, heterogeneity, heterogeneity_label) + ctx.present_controls(st, controls)
    covs = [c for c in covariates if c in st.columns]
    if not covs:
        return []
    st["eb_weight"] = ec.entropy_balance_weights(st, "Treat", covs)
    out: list[Table] = []
    bal = ec.compute_smd_balance(st, "Treat", covs, weights_col="eb_weight")
    if not bal.empty:
        out.append(Table(balance_table, bal))
    rows = fit_rows(ctx, st, outcomes, x, ("n_obs", "n_firms", "r2_within"), weights_col="eb_weight")
    if rows:
        out.append(Table(table, pd.DataFrame(rows)))
    return out
