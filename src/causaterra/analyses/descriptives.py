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
    """Units, unit-periods, non-missing counts and binding-treatment observations per group."""
    aggs: dict = {"firms": ("ticker", "nunique"), "firm_years": ("ticker", "count")}
    for obs_name, col in (count_cols or {}).items():
        if col in ctx.panel.columns:
            aggs[obs_name] = (col, "count")
    binding = ctx.binding_value
    aggs[binding_count_name] = ("Regime", lambda s: int((s == binding).sum()))
    return [Table(table, ctx.panel.groupby(by).agg(**aggs), index=True)]
