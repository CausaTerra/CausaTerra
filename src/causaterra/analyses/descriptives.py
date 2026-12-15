"""
causaterra.analyses.descriptives
Sample description: summary statistics and coverage by group.
"""

from __future__ import annotations

from causaterra.analyses.base import AnalysisContext, Table, register_analysis


@register_analysis("descriptives", needs_stacked=False)
def descriptives(
    ctx: AnalysisContext,
    *,
    columns: list[str],
    table: str = "descriptives",
) -> list[Table]:
    """Count, mean, SD and quartiles of the listed panel columns that exist."""
    cols = [c for c in dict.fromkeys(columns) if c in ctx.panel.columns]
    if not cols:
        return []
    out = ctx.panel[cols].describe(percentiles=[0.25, 0.5, 0.75]).T[["count", "mean", "std", "25%", "50%", "75%"]]
    out.index.name = "Variable"
    return [Table(table, out, index=True)]


@register_analysis("coverage", needs_stacked=False)
def coverage(
    ctx: AnalysisContext,
    *,
    by: str = "jurisdiction",
    count_cols: dict[str, str] | None = None,
    binding_count_name: str = "binding_obs",
    table: str = "coverage",
) -> list[Table]:
    """Units, unit-periods, non-missing counts and (when a discrete treatment exists) binding-treatment obs per group."""
    if by not in ctx.panel.columns:
        return []
    ucol = ctx.unit_col if ctx.unit_col in ctx.panel.columns else "ticker"
    aggs: dict = {"firms": (ucol, "nunique"), "firm_years": (ucol, "count")}
    for obs_name, col in (count_cols or {}).items():
        if col in ctx.panel.columns:
            aggs[obs_name] = (col, "count")
    rcol = ctx.regime_col if (ctx.regime_col and ctx.regime_col in ctx.panel.columns) else (
        "Regime" if "Regime" in ctx.panel.columns and ctx.design_type in ("absorbing_binary", "on_off") else None
    )
    if rcol is not None and ctx.design_type in ("absorbing_binary", "on_off"):
        binding = ctx.binding_value
        aggs[binding_count_name] = (rcol, lambda s: int((s == binding).sum()))
    return [Table(table, ctx.panel.groupby(by).agg(**aggs), index=True)]
