"""
causaterra.analyses.leadlag
Unstacked firm-year analyses on the full panel: lead-lag outcomes on an exposure and a
shock, and the matching two-way FE 2SLS.

Both use unit and sector-year fixed effects, winsorise each outcome at 1/99 %, and run
only when the exposure, the shock and at least one outcome are in the panel.
"""

from __future__ import annotations

import pandas as pd

from causaterra import econometrics as ec
from causaterra.analyses.base import AnalysisContext, Table, register_analysis


def _leadlag_frame(
    ctx: AnalysisContext,
    outcomes: list[str],
    require: list[str],
    year_range: list[int] | None,
) -> tuple[pd.DataFrame | None, list[str]]:
    tcol = ctx.time_col if (ctx.time_col and ctx.time_col in ctx.panel.columns) else ("year" if "year" in ctx.panel.columns else None)
    scol = ctx.sector_col if (ctx.sector_col and ctx.sector_col in ctx.panel.columns) else ("sector" if "sector" in ctx.panel.columns else None)
    if tcol is None or scol is None:
        return None, []
    present = [c for c in outcomes if c in ctx.panel.columns]
    if not present or not all(c in ctx.panel.columns for c in require):
        return None, []
    frame = ctx.panel
    if year_range is not None:
        lo, hi = year_range
        frame = frame[(frame[tcol] >= lo) & (frame[tcol] <= hi)]
    frame = frame.copy()
    frame["ind_year"] = frame[scol].astype(str) + "_" + frame[tcol].astype(str)
    return frame, present


@register_analysis("leadlag", needs_stacked=False)
def leadlag(
    ctx: AnalysisContext,
    *,
    outcomes: list[str],
    exposure: str,
    shock: str,
    exog: list[str] | None = None,
    year_range: list[int] | None = None,
    interaction_name: str | None = None,
    table: str = "leadlag",
) -> list[Table]:
    """Outcome_w ~ exposure + shock + exposure x shock + exog, unit and sector-year FE."""
    frame, present = _leadlag_frame(ctx, outcomes, [shock, exposure], year_range)
    if frame is None:
        return []
    ucol = ctx.unit_col if ctx.unit_col in frame.columns else "ticker"
    inter = interaction_name or f"{exposure}_x_Shock"
    frame[inter] = frame[exposure] * frame[shock]
    exog_present = [c for c in (exog or []) if c in frame.columns]
    rows = []
    for out in present:
        frame[f"{out}_w"] = ec.winsorize_series(frame[out])
        res = ec.fit_twoway_fe_ols(
            frame, f"{out}_w", [exposure, shock, inter] + exog_present,
            fe1_col=ucol, fe2_col="ind_year", **ctx.fit_kwargs(),
        )
        if res:
            for term in res["terms"]:
                rows.append({"outcome": out, "n_obs": res["n_obs"], "n_firms": res["n_firms"], "n_clusters": res["n_clusters"], "r2_within": res["r2_within"], **term})
    return [Table(table, pd.DataFrame(rows))]


@register_analysis("iv", needs_stacked=False)
def iv(
    ctx: AnalysisContext,
    *,
    outcomes: list[str],
    endog: list[str],
    instruments: list[str],
    exog: list[str] | None = None,
    require: list[str] | None = None,
    year_range: list[int] | None = None,
    table: str = "iv",
) -> list[Table]:
    """Two-way FE 2SLS of each winsorised outcome on `endog`, instrumented by `instruments`."""
    frame, present = _leadlag_frame(ctx, outcomes, list(require or []), year_range)
    if frame is None or not endog or not instruments:
        return []
    if not all(c in frame.columns for c in endog + instruments):
        return []
    ucol = ctx.unit_col if ctx.unit_col in frame.columns else "ticker"
    exog_present = [c for c in (exog or []) if c in frame.columns]
    rows = []
    for out in present:
        frame[f"{out}_w"] = ec.winsorize_series(frame[out])
        res = ec.fit_twoway_fe_iv(
            frame, f"{out}_w", endog_cols=endog, instr_cols=instruments, exog_cols=exog_present,
            fe1_col=ucol, fe2_col="ind_year",
            cluster1_col=ctx.cluster1_col, cluster2_col=ctx.cluster2_col,
            unit_col=ctx.unit_col,
        )
        if res:
            for term in res["terms"]:
                rows.append({"outcome": out, "n_obs": res["n_obs"], "n_firms": res["n_firms"], "first_stage_f": res["first_stage_f"], **term})
    return [Table(table, pd.DataFrame(rows))] if rows else []
