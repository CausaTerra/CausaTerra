"""
causaterra.plugins.overlay
Merge registered adapter outputs onto a study panel.
"""

from __future__ import annotations

import pandas as pd

from causaterra.core.licence import DataMeta


def load_adapter_overlays_with_meta(
    panel_df: pd.DataFrame,
    adapter_names: list[str],
    *,
    unit_col: str = "ticker",
    time_col: str | None = "year",
) -> tuple[pd.DataFrame, list[DataMeta], dict[str, list[str]]]:
    """
    Resolve registered `causaterra.plugins` adapters by name, call `.load()`,
    merge any non-empty overlays onto `panel_df` on `(unit_col, time_col)` (or `unit_col`
    when `time_col` is None), and return `(merged_df, loaded_metas, column_origins)`.
    """
    if not adapter_names:
        return panel_df, [], {}

    from causaterra.plugins import get_adapter

    join_keys = [unit_col] if time_col is None else [unit_col, time_col]
    out = panel_df.copy()
    metas: list[DataMeta] = []
    col_origins: dict[str, list[str]] = {}
    for name in adapter_names:
        adapter = get_adapter(name)
        overlay = adapter.load()
        if overlay is None or overlay.empty:
            continue
        if not set(join_keys).issubset(overlay.columns):
            continue
        ov = overlay.drop_duplicates(subset=join_keys).copy()
        if time_col is not None:
            ov[time_col] = pd.to_numeric(ov[time_col], errors="coerce")
            ov = ov.dropna(subset=[time_col])
            ov[time_col] = ov[time_col].astype(out[time_col].dtype if time_col in out.columns else int)
        added_cols = [c for c in ov.columns if c not in join_keys]
        existing_cols = [c for c in added_cols if c in out.columns]
        merged = out.merge(ov, on=join_keys, how="left", suffixes=("", "__ov"))
        for col in existing_cols:
            ov_col = f"{col}__ov"
            if ov_col in merged.columns:
                merged[col] = merged[col].combine_first(merged[ov_col])
                merged = merged.drop(columns=[ov_col])
        out = merged
        metas.append(adapter.meta)
        for col in added_cols:
            col_origins.setdefault(col, []).append(adapter.name)
    return out, metas, col_origins


def load_adapter_overlays(
    panel_df: pd.DataFrame,
    adapter_names: list[str],
    *,
    unit_col: str = "ticker",
    time_col: str | None = "year",
) -> pd.DataFrame:
    """
    Resolve registered `causaterra.plugins` adapters by name, call `.load()`,
    and merge any non-empty overlays onto `panel_df` on `(unit_col, time_col)`.
    """
    merged, _, _ = load_adapter_overlays_with_meta(
        panel_df, adapter_names, unit_col=unit_col, time_col=time_col
    )
    return merged
