"""
causaterra.plugins.overlay
Merge registered adapter outputs onto a study panel.
"""

from __future__ import annotations

import pandas as pd


def load_adapter_overlays(
    panel_df: pd.DataFrame,
    adapter_names: list[str],
    *,
    unit_col: str = "ticker",
    time_col: str = "year",
) -> pd.DataFrame:
    """
    Resolve registered `causaterra.plugins` adapters by name, call `.load()`,
    and merge any non-empty overlays onto `panel_df` on `(unit_col, time_col)`.
    """
    if not adapter_names:
        return panel_df

    from causaterra.plugins import get_adapter

    out = panel_df.copy()
    for name in adapter_names:
        adapter = get_adapter(name)
        overlay = adapter.load()
        if overlay is None or overlay.empty:
            continue
        if not {unit_col, time_col}.issubset(overlay.columns):
            continue
        ov = overlay.drop_duplicates(subset=[unit_col, time_col]).copy()
        ov[time_col] = pd.to_numeric(ov[time_col], errors="coerce")
        ov = ov.dropna(subset=[time_col])
        ov[time_col] = ov[time_col].astype(out[time_col].dtype if time_col in out.columns else int)
        existing_cols = [c for c in ov.columns if c not in (unit_col, time_col) and c in out.columns]
        merged = out.merge(ov, on=[unit_col, time_col], how="left", suffixes=("", "__ov"))
        for col in existing_cols:
            ov_col = f"{col}__ov"
            if ov_col in merged.columns:
                merged[col] = merged[col].combine_first(merged[ov_col])
                merged = merged.drop(columns=[ov_col])
        out = merged
    return out
