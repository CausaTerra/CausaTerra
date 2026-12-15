"""
causaterra.analyses.robustness
In-time placebo with leave-one-group-out, and Heckman two-step selection correction.
"""

from __future__ import annotations

import pandas as pd

from causaterra import econometrics as ec
from causaterra.analyses.base import AnalysisContext, Table, register_analysis
from causaterra.analyses.did import add_did_terms


@register_analysis("placebo_loo")
def placebo_loo(
    ctx: AnalysisContext,
    *,
    outcome: str,
    shifts: list[int] | None = None,
    loo_col: str = "jurisdiction",
    loo_terms: list[str] | None = None,
    loo_max_boot: int = 199,
    heterogeneity: str | None = None,
    heterogeneity_label: str | None = None,
    controls: list[str] | None = None,
    table: str = "placebo_loo",
) -> list[Table]:
    """Fake mandate `shift` years early in the pre-period, then drop one `loo_col` group at a time."""
    st = ctx.stacked.copy()
    did_terms = add_did_terms(st, heterogeneity, heterogeneity_label)
    controls_present = ctx.present_controls(st, controls)
    lab = heterogeneity_label or heterogeneity
    rows: list[dict] = []
    if outcome not in st.columns:
        return []

    pre_only = st[st["year"] < st["cohort_c"]].copy()
    for shift in [2, 3] if shifts is None else shifts:
        pre_only["Fake_Post"] = (pre_only["year"] >= (pre_only["cohort_c"] - shift)).astype(int)
        pre_only["Fake_Treat_x_Post"] = pre_only["Treat"] * pre_only["Fake_Post"]
        fake = ["Fake_Treat_x_Post"]
        if heterogeneity:
            pre_only[f"Fake_Post_x_{lab}"] = pre_only["Fake_Post"] * pre_only[heterogeneity]
            pre_only["Fake_Triple"] = pre_only["Treat"] * pre_only["Fake_Post"] * pre_only[heterogeneity]
            fake += [f"Fake_Post_x_{lab}", "Fake_Triple"]
        res = ec.fit_twoway_fe_ols(pre_only, outcome, fake + controls_present, **ctx.fit_kwargs())
        if res:
            for term in res["terms"]:
                rows.append({"spec": f"Placebo_m{shift}yr", "n_obs": res["n_obs"], "n_firms": res["n_firms"], **term})

    keep_terms = set(loo_terms) if loo_terms is not None else {did_terms[0], did_terms[-1]}
    for group in sorted(st[loo_col].dropna().unique()):
        res = ec.fit_twoway_fe_ols(
            st[st[loo_col] != group], outcome, did_terms + controls_present,
            **ctx.fit_kwargs(n_boot=min(ctx.n_boot, loo_max_boot)),
        )
        if res:
            for term in res["terms"]:
                if term["term"] in keep_terms:
                    rows.append({"spec": f"LOO_drop_{group}", "n_obs": res["n_obs"], "n_firms": res["n_firms"], **term})
    return [Table(table, pd.DataFrame(rows))] if rows else []


@register_analysis("heckman")
def heckman(
    ctx: AnalysisContext,
    *,
    outcomes: list[str],
    selection_col: str,
    heterogeneity: str | None = None,
    heterogeneity_label: str | None = None,
    controls: list[str] | None = None,
    table: str = "heckman",
) -> list[Table]:
    """Heckman two-step: peer disclosure rate -> probit -> IMR added to the stacked DiD."""
    st = ctx.stacked.copy()
    if selection_col not in st.columns:
        return []
    did_terms = add_did_terms(st, heterogeneity, heterogeneity_label)
    controls_present = ctx.present_controls(st, controls)
    rows = []
    for outcome in [c for c in outcomes if c in st.columns]:
        res = ec.fit_heckman_selection(
            st,
            outcome_col=outcome,
            treat_cols=did_terms,
            cov_cols=controls_present,
            selection_col=selection_col,
            cluster1_col=ctx.cluster1_col,
            cluster2_col=ctx.cluster2_col,
            bootstrap_col=ctx.bootstrap_col,
            n_boot=ctx.n_boot,
            seed=ctx.seed,
        )
        if not res:
            continue
        sec = res["second_stage"]
        for term in sec["terms"]:
            rows.append(
                {
                    "outcome": outcome,
                    "first_stage_n": res["first_stage_n"],
                    "first_stage_pseudo_r2": res["first_stage_pseudo_r2"],
                    "peer_iv_coef": res["peer_iv_coef"],
                    "peer_iv_z": res["peer_iv_z"],
                    "n_obs": sec["n_obs"],
                    "n_firms": sec["n_firms"],
                    **term,
                }
            )
    return [Table(table, pd.DataFrame(rows))] if rows else []
