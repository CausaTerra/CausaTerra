"""
causaterra.analyses.robustness
In-time placebo with leave-one-group-out, and Heckman two-step selection correction.
"""

from __future__ import annotations

import numpy as np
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
    """
    In-time placebo, then leave-one-group-out.

    Placebo: within the pre-period, pretend the mandate started `shift` years before the
    cohort year and estimate the fake DiD term Treat x Fake_Post. Shifts default to
    2 .. pre_window - 1; a shift equal to the pre-window makes Fake_Post 1 for every
    pre-period row, so the term is absorbed by the unit-cohort fixed effect and such shifts
    are skipped. With `heterogeneity`, the sample keeps the main specification's rows
    (non-missing heterogeneity). Each placebo row also reports firm-clustered SEs
    (`se_firm`, `p_firm`, clustering on the secondary cluster) and, for the fake DiD term,
    a restricted (null-imposed) Webb wild cluster bootstrap p-value (`p_wcr_webb`).

    Leave-one-out: the main DiD re-estimated dropping one `loo_col` group at a time.
    """
    st = ctx.stacked.copy()
    did_terms = add_did_terms(st, heterogeneity, heterogeneity_label)
    controls_present = ctx.present_controls(st, controls)
    rows: list[dict] = []
    if outcome not in st.columns:
        return []

    tcol = ctx.time_col if (ctx.time_col and ctx.time_col in st.columns) else "year"
    pre_only = st[st[tcol] < st["cohort_c"]].copy()
    pre_window = int(-st["rel_time"].min()) if "rel_time" in st.columns and not st.empty else 0
    if shifts is None:
        shifts = list(range(2, pre_window))
    unidentified = [s for s in shifts if s >= pre_window]
    if unidentified:
        print(f"[placebo_loo] Skipping shifts {unidentified}: not identified with a {pre_window}-year pre-window.")
    x = ["Fake_Treat_x_Post"] + controls_present
    sample_req = [outcome] + ([heterogeneity] if heterogeneity else [])
    for shift in [s for s in shifts if s < pre_window]:
        pre_only["Fake_Post"] = (pre_only[tcol] >= (pre_only["cohort_c"] - shift)).astype(int)
        pre_only["Fake_Treat_x_Post"] = pre_only["Treat"] * pre_only["Fake_Post"]
        sample = pre_only.dropna(subset=sample_req)
        res = ec.fit_twoway_fe_ols(sample, outcome, x, **ctx.fit_kwargs())
        if not res:
            continue
        firm_res = ec.fit_twoway_fe_ols(
            sample, outcome, x,
            cluster1_col=ctx.cluster2_col, cluster2_col=ctx.cluster2_col, bootstrap_col=ctx.bootstrap_col,
            n_boot=0, seed=ctx.seed,
        )
        firm_se = {t["term"]: (t["se_twoway"], t["p_asym"]) for t in firm_res["terms"]} if firm_res else {}
        wcr = ec.restricted_wild_cluster_bootstrap_p(
            sample, outcome, x, "Fake_Treat_x_Post",
            cluster_col=ctx.bootstrap_col, n_boot=ctx.n_boot, seed=ctx.seed,
        )
        for term in res["terms"]:
            row = {"spec": f"Placebo_m{shift}yr", "n_obs": res["n_obs"], "n_firms": res["n_firms"], **term}
            row["se_firm"], row["p_firm"] = firm_se.get(term["term"], (np.nan, np.nan))
            row["p_wcr_webb"] = wcr["p_wcr_webb"] if (wcr and term["term"] == "Fake_Treat_x_Post") else np.nan
            rows.append(row)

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
            sector_col=ctx.sector_col,
            time_col=ctx.time_col or "year",
            unit_col=ctx.unit_col,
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
