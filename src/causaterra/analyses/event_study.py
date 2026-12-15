"""
causaterra.analyses.event_study
Dynamic event study on the stacked panel with a joint pre-trend test, and the
moderation (pre-period moderator x Treat x Post) analysis.
"""

from __future__ import annotations

import pandas as pd

from causaterra import econometrics as ec
from causaterra.analyses.base import AnalysisContext, Table, register_analysis


def tau_name(tau: int) -> str:
    """Column name of the Treat x 1{rel_time == tau} indicator, e.g. -3 -> Treat_x_tau_m3."""
    return f"Treat_x_tau_{int(tau)}".replace("-", "m")


@register_analysis("event_study")
def event_study(
    ctx: AnalysisContext,
    *,
    outcomes: list[str],
    pretrend_leads: list[int] | None = None,
    reference: int = -1,
    controls: list[str] | None = None,
    primary_outcome: str | None = None,
    primary_table: str | None = None,
    plot: bool = True,
    figure: str | None = None,
    table: str = "event_study",
) -> list[Table]:
    """Leads and lags relative to `reference` with a joint F-test on the pre-trend leads."""
    st = ctx.stacked.copy()
    taus = sorted(int(t) for t in st["rel_time"].dropna().unique() if t != reference)
    ev_cols = []
    for tau in taus:
        cname = tau_name(tau)
        st[cname] = ((st["Treat"] == 1) & (st["rel_time"] == tau)).astype(int)
        ev_cols.append(cname)
    # Default: every pre-period lead in the window (reference period already excluded).
    leads = [t for t in taus if t < 0] if pretrend_leads is None else pretrend_leads
    pretrend_cols = [c for c in (tau_name(t) for t in leads) if c in ev_cols]
    x = ev_cols + ctx.present_controls(st, controls)

    rows = []
    for outcome in outcomes:
        if outcome not in st.columns:
            continue
        res = ec.fit_twoway_fe_ols(st, outcome, x, **ctx.fit_kwargs(), joint_test_cols=pretrend_cols)
        if not res:
            continue
        for term in res["terms"]:
            rows.append(
                {
                    "outcome": outcome,
                    "n_obs": res["n_obs"],
                    "n_firms": res["n_firms"],
                    "pretrend_joint_f": res["joint_f"],
                    "pretrend_joint_p": res["joint_p"],
                    **term,
                }
            )
    if not rows:
        return []

    ev_df = pd.DataFrame(rows)
    out = [Table(table, ev_df)]
    primary = primary_outcome or outcomes[0]
    if primary_table:
        sub = ev_df[ev_df["outcome"] == primary]
        if not sub.empty:
            out.append(Table(primary_table, sub))
    if plot:
        ec.plot_event_study(ev_df, ctx.out_dir, outcome=primary, filename_stem=figure or f"fig_{table}")
    return out


@register_analysis("moderation")
def moderation(
    ctx: AnalysisContext,
    *,
    outcome: str,
    moderators: list[str],
    controls: list[str] | None = None,
    table: str = "moderation",
) -> list[Table]:
    """Treat x Post x M, with each moderator M frozen at its pre-mandate (t0 - 1) value."""
    st = ctx.stacked.copy()
    st["Treat_x_Post"] = st["Treat"] * st["Post"]
    controls_present = ctx.present_controls(st, controls)
    tcol = ctx.time_col if (ctx.time_col and ctx.time_col in st.columns) else "year"
    rows = []
    for mod in moderators:
        if mod not in st.columns or outcome not in st.columns:
            continue
        pre = st[st[tcol] == st["cohort_c"] - 1].groupby("unit_cohort")[mod].first().to_dict()
        st[f"{mod}_pre"] = st["unit_cohort"].map(pre).fillna(st[mod])
        st[f"Post_x_{mod}"] = st["Post"] * st[f"{mod}_pre"]
        st[f"Treat_x_Post_x_{mod}"] = st["Treat"] * st["Post"] * st[f"{mod}_pre"]
        res = ec.fit_twoway_fe_ols(
            st, outcome, ["Treat_x_Post", f"Post_x_{mod}", f"Treat_x_Post_x_{mod}"] + controls_present,
            **ctx.fit_kwargs(),
        )
        if res:
            for term in res["terms"]:
                rows.append({"moderator": mod, "n_obs": res["n_obs"], "n_firms": res["n_firms"], **term})
    return [Table(table, pd.DataFrame(rows))]
