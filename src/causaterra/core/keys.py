"""
causaterra.core.keys
Entity–time backbone for cross-pillar sustainability panels:
- Canonical schemas for the five linked entity tables (`firms`, `facilities`, `grid_regions`,
  `sectors`, `cloud_regions`) and interval-dated `entity_links`.
- `EntityCrosswalk`: point-in-time parent/child entity resolution (`[valid_from, valid_to]`)
  with explicit tracking of snapshot fallbacks (`as_of_fallback`) to prevent silent M&A
  look-ahead bias.
- `RollupRule` & `rollup_panel`: ratio-safe cross-entity and cross-frequency aggregation
  (`sum`, `weighted_mean`, `ratio_of_sums`) with `min_coverage` thresholds.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from causaterra.core.units import UnitError, stripped

ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "firms": (
        "firm_id",
        "lei",
        "isin",
        "figi",
        "cik",
        "company_number",
        "country_iso3",
        "nace",
        "isic",
        "naics",
        "exiobase_sector",
        "is_active_spine",
    ),
    "facilities": (
        "facility_id",
        "name",
        "lat",
        "lon",
        "country_iso3",
        "grid_zone",
        "sector_code",
    ),
    "grid_regions": (
        "grid_zone",
        "country_iso3",
        "ember_region",
    ),
    "sectors": (
        "sector_code",
        "nace",
        "isic",
        "naics",
        "exiobase_sector",
    ),
    "cloud_regions": (
        "provider",
        "region_code",
        "grid_zone",
        "country_iso3",
    ),
    "entity_links": (
        "child_type",
        "child_id",
        "parent_type",
        "parent_id",
        "valid_from",
        "valid_to",
        "ownership_weight",
        "link_source",
        "as_of_fallback",
    ),
}

STRING_IDENTIFIER_COLUMNS: frozenset[str] = frozenset(
    {
        "firm_id",
        "ticker",
        "lei",
        "isin",
        "figi",
        "cik",
        "company_number",
        "country_iso3",
        "nace",
        "isic",
        "naics",
        "exiobase_sector",
        "facility_id",
        "grid_zone",
        "sector_code",
        "provider",
        "region_code",
        "child_type",
        "child_id",
        "parent_type",
        "parent_id",
        "climate_trace_id",
        "epa_ghgrp_id",
        "eutl_id",
        "nger_id",
    }
)

VALID_ROLLUP_AGGS = frozenset({"sum", "weighted_mean", "ratio_of_sums"})
VALID_FREQUENCIES = ("hour", "day", "month", "quarter", "year")


def preserve_string_identifiers(df: pd.DataFrame, extra_cols: Sequence[str] = ()) -> pd.DataFrame:
    """
    Cast known identifier columns (CIK, NACE, NAICS, LEI, ISIN, company numbers, etc.) to
    pandas nullable `string` dtype so leading zeros are preserved in Parquet and in-memory joins.
    """
    out = df.copy()
    targets = STRING_IDENTIFIER_COLUMNS | set(extra_cols)
    for col in out.columns:
        if col in targets:
            out[col] = out[col].astype("string")
    return out


def normalize_time_key(series: pd.Series, to_frequency: str = "year") -> pd.Series:
    """
    Bucket timestamps, date strings, or numeric years into `to_frequency`
    (`'year'`, `'quarter'`, `'month'`, `'day'`).
    """
    freq = to_frequency.strip().lower()
    if freq not in VALID_FREQUENCIES:
        raise ValueError(f"Unsupported frequency {to_frequency!r}; expected one of {VALID_FREQUENCIES}.")

    if freq == "year" and pd.api.types.is_integer_dtype(series):
        return series.astype(int)
    if freq == "year" and pd.api.types.is_numeric_dtype(series):
        return pd.to_numeric(series, errors="coerce").astype("Int64")

    dt = pd.to_datetime(series, utc=True, errors="coerce")
    if freq == "year":
        return dt.dt.year
    if freq == "quarter":
        return dt.dt.to_period("Q").astype("string")
    if freq == "month":
        return dt.dt.strftime("%Y-%m")
    if freq == "day":
        return dt.dt.strftime("%Y-%m-%d")
    return dt.dt.strftime("%Y-%m-%dT%H:00:00Z")


class EntityCrosswalk:
    """
    Interval-dated entity crosswalk mapping child entities (e.g. `facility`, `subsidiary`,
    `service`) onto parent entities (e.g. `firm`, `grid_region`) over `[valid_from, valid_to]`.
    """

    def __init__(self, links: pd.DataFrame) -> None:
        req = {"child_type", "child_id", "parent_type", "parent_id"}
        missing = req - set(links.columns)
        if missing:
            raise ValueError(f"EntityCrosswalk links missing required columns: {sorted(missing)}")
        df = preserve_string_identifiers(links)
        if "valid_from" not in df.columns:
            df["valid_from"] = np.nan
        if "valid_to" not in df.columns:
            df["valid_to"] = np.nan
        if "ownership_weight" not in df.columns:
            df["ownership_weight"] = 1.0
        else:
            df["ownership_weight"] = pd.to_numeric(df["ownership_weight"], errors="coerce").fillna(1.0)
        if "link_source" not in df.columns:
            df["link_source"] = "unspecified"
        undated = df["valid_from"].isna() & df["valid_to"].isna()
        if "as_of_fallback" not in df.columns:
            # Undated links (both valid_from and valid_to missing) default to snapshot fallbacks.
            df["as_of_fallback"] = undated
        else:
            df["as_of_fallback"] = df["as_of_fallback"].where(df["as_of_fallback"].notna(), undated).astype(bool)
        self.links = df

    @classmethod
    def from_home(cls, home: Any) -> EntityCrosswalk:
        return cls(home.read_entity("entity_links"))

    def resolve(
        self,
        df: pd.DataFrame,
        *,
        child_col: str,
        child_type: str,
        parent_type: str = "firm",
        time_col: str | None = "year",
        parent_out_col: str = "firm_id",
        weight_out_col: str = "ownership_weight",
        allow_as_of_fallback: bool = True,
    ) -> tuple[pd.DataFrame, dict[str, Any]]:
        """
        Join interval-valid parent IDs and ownership weights onto `df`.

        When `time_col` is given, only links whose `[valid_from, valid_to]` interval covers each
        row's year/date are kept. Undated/snapshot links (`as_of_fallback == True`) are excluded
        when `allow_as_of_fallback=False`, and counted in `diagnostics["as_of_fallback_rows"]`
        when allowed.
        """
        if child_col not in df.columns:
            raise KeyError(f"Child column {child_col!r} not in DataFrame.")

        sub_links = self.links[
            (self.links["child_type"] == child_type) & (self.links["parent_type"] == parent_type)
        ].copy()
        if not allow_as_of_fallback:
            sub_links = sub_links[~sub_links["as_of_fallback"]].copy()

        work = df.copy()
        work["_ct_row_id"] = np.arange(len(work))
        work["_ct_child_key"] = work[child_col].astype("string")

        link_cols = ["child_id", "parent_id", "valid_from", "valid_to", "ownership_weight", "as_of_fallback"]
        merged = work.merge(
            sub_links[link_cols],
            left_on="_ct_child_key",
            right_on="child_id",
            how="left",
        )

        if time_col is not None and time_col in merged.columns:
            row_year = normalize_time_key(merged[time_col], "year").astype("Float64")
            vf = pd.to_numeric(merged["valid_from"], errors="coerce").astype("Float64")
            vt = pd.to_numeric(merged["valid_to"], errors="coerce").astype("Float64")

            valid_mask = merged["parent_id"].notna() & (vf.isna() | (row_year >= vf)) & (vt.isna() | (row_year <= vt))
            in_window = merged[valid_mask].copy()
            # Prefer dated point-in-time links over snapshot as_of_fallback links for the same row & parent
            if not in_window.empty:
                fb_col = in_window["as_of_fallback"].where(in_window["as_of_fallback"].notna(), False).astype(bool)
                has_dated = set(in_window.loc[~fb_col, "_ct_row_id"])
                if has_dated:
                    in_window = in_window[(~in_window["_ct_row_id"].isin(has_dated)) | (~fb_col)]
            unmatched_ids = set(work["_ct_row_id"]) - set(in_window["_ct_row_id"])
            if unmatched_ids:
                unmatched = work[work["_ct_row_id"].isin(unmatched_ids)].copy()
                unmatched["parent_id"] = pd.NA
                unmatched["ownership_weight"] = np.nan
                unmatched["as_of_fallback"] = False
                combined = pd.concat([in_window, unmatched], ignore_index=True)
            else:
                combined = in_window
            combined = combined.sort_values("_ct_row_id").reset_index(drop=True)
        else:
            combined = merged

        matched_mask = combined["parent_id"].notna()
        fb_final = combined["as_of_fallback"].where(combined["as_of_fallback"].notna(), False).astype(bool)
        fallback_rows = int((matched_mask & fb_final).sum())
        matched_rows = int(matched_mask.sum())
        unmatched_rows = int((~matched_mask).sum())

        combined[parent_out_col] = combined["parent_id"].astype("string")
        combined[weight_out_col] = combined["ownership_weight"]
        drop_temp = ["_ct_row_id", "_ct_child_key", "child_id", "parent_id", "valid_from", "valid_to", "as_of_fallback"]
        if weight_out_col != "ownership_weight":
            drop_temp.append("ownership_weight")
        out = combined.drop(columns=[c for c in drop_temp if c in combined.columns])

        diagnostics = {
            "child_type": child_type,
            "parent_type": parent_type,
            "input_rows": int(len(df)),
            "output_rows": int(len(out)),
            "matched_rows": matched_rows,
            "unmatched_rows": unmatched_rows,
            "as_of_fallback_rows": fallback_rows,
        }
        return out, diagnostics


@dataclass(frozen=True)
class RollupRule:
    """
    Explicit aggregation contract for rolling high-frequency or sub-entity metrics up to a
    coarser study unit-period (e.g. `service-day -> firm-year` or `facility-year -> firm-year`).

    A unit column declared in `unit_cols`, or else named `<column>_unit`, must hold one unit
    per group for the rows that contribute. The output then carries `<out_col>_unit`.

    Unweighted averages of ratios/intensities (e.g. SCI, carbon intensity) are disallowed:
    use `agg="ratio_of_sums"` with `numerator_col` and `denominator_col`, or
    `agg="weighted_mean"` with `weight_col`.
    """

    out_col: str
    agg: str
    value_col: str | None = None
    weight_col: str | None = None
    numerator_col: str | None = None
    denominator_col: str | None = None
    min_coverage: float = 0.80
    expected_count: int | str | None = None
    unit_cols: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.agg not in VALID_ROLLUP_AGGS:
            raise ValueError(
                f"RollupRule({self.out_col!r}): unsupported agg={self.agg!r}; "
                f"use one of {sorted(VALID_ROLLUP_AGGS)} (unweighted 'mean' of ratios is prohibited)."
            )
        if not (0.0 < self.min_coverage <= 1.0):
            raise ValueError(f"RollupRule({self.out_col!r}): min_coverage must be in (0, 1], got {self.min_coverage}.")
        if self.agg == "sum" and not self.value_col:
            raise ValueError(f"RollupRule({self.out_col!r}, agg='sum') requires `value_col`.")
        if self.agg == "weighted_mean" and (not self.value_col or not self.weight_col):
            raise ValueError(
                f"RollupRule({self.out_col!r}, agg='weighted_mean') requires `value_col` and `weight_col`."
            )
        if self.agg == "ratio_of_sums" and (not self.numerator_col or not self.denominator_col):
            raise ValueError(
                f"RollupRule({self.out_col!r}, agg='ratio_of_sums') requires `numerator_col` and `denominator_col`."
            )
        own = {self.value_col, self.weight_col, self.numerator_col, self.denominator_col}
        unknown = sorted(set(self.unit_cols) - own)
        if unknown:
            raise ValueError(f"RollupRule({self.out_col!r}): unit_cols names columns the rule does not use: {unknown}.")

    def inputs(self) -> tuple[str, ...]:
        """The columns this aggregation reads; the first one or two decide the output unit."""
        if self.agg == "sum":
            return (self.value_col,)
        if self.agg == "weighted_mean":
            return (self.value_col, self.weight_col)
        return (self.numerator_col, self.denominator_col)

    def unit_column(self, column: str, df: pd.DataFrame) -> str | None:
        """The column holding the unit of `column`, when one is declared."""
        declared = self.unit_cols.get(column)
        if declared is None:
            return f"{column}_unit" if f"{column}_unit" in df.columns else None
        if declared not in df.columns:
            raise UnitError(f"RollupRule({self.out_col!r}): the unit column {declared!r} of {column!r} is not in the data.")
        return declared

    def has_output_unit(self, df: pd.DataFrame) -> bool:
        columns = self.inputs() if self.agg == "ratio_of_sums" else self.inputs()[:1]
        return any([self.unit_column(c, df) is not None for c in columns])


# Every grouping in a roll-up must list the same groups in the same order, because unit labels
# are placed by group number. `observed` is explicit: pandas 2 would otherwise list every
# combination of categorical keys.
_GROUPS: dict[str, Any] = {"dropna": False, "sort": True, "observed": True}


def _group_units(
    work: pd.DataFrame, rule: RollupRule, valid: pd.Series, group_cols: list[str]
) -> dict[str, pd.Series]:
    """For each input of `rule` with a declared unit: the one unit of each group, by group number."""
    declared = {c: rule.unit_column(c, work) for c in rule.inputs()}
    declared = {c: u for c, u in declared.items() if u is not None}
    if not declared:
        return {}
    group = work.groupby(group_cols, **_GROUPS).ngroup()
    found: dict[str, pd.Series] = {}
    for column, unit_col in declared.items():
        units = stripped(work[unit_col])[valid]
        by_group = units.groupby(group[valid])
        mixed = units.isna().groupby(group[valid]).any() | (by_group.nunique() > 1)
        if mixed.any():
            number = mixed[mixed].index[0]
            rows = units[group[valid] == number]
            held = sorted({"no unit" if pd.isna(u) else repr(u) for u in rows})
            first = group == number
            raise UnitError(
                f"RollupRule({rule.out_col!r}): {column!r} holds {', '.join(held)} in group "
                + ", ".join(f"{c}={work.loc[first, c].tolist()[0]!r}" for c in group_cols)
                + "."
            )
        found[column] = by_group.first()
    return found


def rollup_panel(
    df: pd.DataFrame,
    *,
    group_cols: Sequence[str],
    rules: Sequence[RollupRule],
    entity_weight_col: str | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """
    Aggregate `df` to `group_cols` according to explicit `RollupRule`s, optionally scaling by
    `entity_weight_col` (e.g. `ownership_weight` from `EntityCrosswalk.resolve`), and enforce
    each rule's `min_coverage` threshold.
    """
    if not rules:
        raise ValueError("rollup_panel requires at least one RollupRule.")
    missing_grp = [c for c in group_cols if c not in df.columns]
    if missing_grp:
        raise KeyError(f"rollup_panel missing group_cols: {missing_grp}")

    work = df.dropna(subset=list(group_cols)).copy()
    if work.empty:
        cols = list(group_cols)
        for r in rules:
            cols += [r.out_col, *([f"{r.out_col}_unit"] if r.has_output_unit(df) else [])]
        return pd.DataFrame(columns=cols), {"groups": 0, "below_min_coverage": {r.out_col: 0 for r in rules}}

    ent_w = (
        pd.to_numeric(work[entity_weight_col], errors="coerce").fillna(0.0)
        if entity_weight_col and entity_weight_col in work.columns
        else pd.Series(1.0, index=work.index)
    )

    gkeys = list(group_cols)
    grouped = work.groupby(gkeys, **_GROUPS)
    result = grouped.size().rename("_total_rows").reset_index()
    below_cov: dict[str, int] = {}

    for rule in rules:
        if isinstance(rule.expected_count, str):
            exp_series = grouped[rule.expected_count].max().reset_index(drop=True).astype(float)
        elif isinstance(rule.expected_count, int):
            exp_series = pd.Series(float(rule.expected_count), index=result.index)
        else:
            exp_series = result["_total_rows"].astype(float)

        if rule.agg == "sum":
            val = pd.to_numeric(work[rule.value_col], errors="coerce")
            units = _group_units(work, rule, val.notna(), gkeys)
            valid_flag = val.notna().astype(int)
            work["_tmp_v"] = val.fillna(0.0) * ent_w
            work["_tmp_n"] = valid_flag
            agg_df = work.groupby(gkeys, **_GROUPS).agg(
                _sum=("_tmp_v", "sum"), _valid=("_tmp_n", "sum")
            ).reset_index(drop=True)
            cov = agg_df["_valid"] / np.maximum(exp_series, 1.0)
            ok = (agg_df["_valid"] > 0) & (cov + 1e-12 >= rule.min_coverage)
            result[rule.out_col] = np.where(ok, agg_df["_sum"], np.nan)
            below_cov[rule.out_col] = int((~ok).sum())

        elif rule.agg == "weighted_mean":
            val = pd.to_numeric(work[rule.value_col], errors="coerce")
            w_col = pd.to_numeric(work[rule.weight_col], errors="coerce")
            valid = val.notna() & w_col.notna() & (w_col > 0)
            units = _group_units(work, rule, valid, gkeys)
            eff_w = np.where(valid, w_col * ent_w, 0.0)
            work["_tmp_vw"] = np.where(valid, val * eff_w, 0.0)
            work["_tmp_w"] = eff_w
            work["_tmp_n"] = valid.astype(int)
            agg_df = work.groupby(gkeys, **_GROUPS).agg(
                _vw=("_vw" if False else "_tmp_vw", "sum"),
                _w=("_tmp_w", "sum"),
                _valid=("_tmp_n", "sum"),
            ).reset_index(drop=True)
            cov = agg_df["_valid"] / np.maximum(exp_series, 1.0)
            ok = (agg_df["_valid"] > 0) & (agg_df["_w"] > 0) & (cov + 1e-12 >= rule.min_coverage)
            result[rule.out_col] = np.where(ok, agg_df["_vw"] / np.where(agg_df["_w"] > 0, agg_df["_w"], np.nan), np.nan)
            below_cov[rule.out_col] = int((~ok).sum())

        elif rule.agg == "ratio_of_sums":
            num = pd.to_numeric(work[rule.numerator_col], errors="coerce")
            den = pd.to_numeric(work[rule.denominator_col], errors="coerce")
            valid = num.notna() & den.notna()
            units = _group_units(work, rule, valid, gkeys)
            work["_tmp_num"] = np.where(valid, num * ent_w, 0.0)
            work["_tmp_den"] = np.where(valid, den * ent_w, 0.0)
            work["_tmp_n"] = valid.astype(int)
            agg_df = work.groupby(gkeys, **_GROUPS).agg(
                _num=("_tmp_num", "sum"),
                _den=("_tmp_den", "sum"),
                _valid=("_tmp_n", "sum"),
            ).reset_index(drop=True)
            cov = agg_df["_valid"] / np.maximum(exp_series, 1.0)
            ok = (agg_df["_valid"] > 0) & (agg_df["_den"] > 0) & (cov + 1e-12 >= rule.min_coverage)
            result[rule.out_col] = np.where(
                ok, agg_df["_num"] / np.where(agg_df["_den"] > 0, agg_df["_den"], np.nan), np.nan
            )
            below_cov[rule.out_col] = int((~ok).sum())

        if rule.has_output_unit(work):
            labels = [units.get(c, pd.Series(dtype="string")).reindex(range(len(result))) for c in rule.inputs()]
            if rule.agg == "ratio_of_sums":
                unit = labels[0].fillna("?") + "/" + labels[1].fillna("?")
                unit = unit.mask(labels[0].isna() & labels[1].isna())
            else:
                unit = labels[0]
            result[f"{rule.out_col}_unit"] = unit.astype("string").to_numpy()

    result = result.drop(columns=["_total_rows"])
    diagnostics = {
        "groups": int(len(result)),
        "input_rows": int(len(df)),
        "below_min_coverage": below_cov,
    }
    return result, diagnostics


__all__ = [
    "ENTITY_TABLES",
    "EntityCrosswalk",
    "RollupRule",
    "STRING_IDENTIFIER_COLUMNS",
    "VALID_FREQUENCIES",
    "VALID_ROLLUP_AGGS",
    "normalize_time_key",
    "preserve_string_identifiers",
    "rollup_panel",
]
