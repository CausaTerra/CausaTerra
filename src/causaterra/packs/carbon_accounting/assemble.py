"""
causaterra.packs.carbon_accounting.assemble
Assemble a firm-year carbon-accounting panel from processed source files in a study's
data folder.

Steps, in order:
 1. Financials: a base file, then backfills from further sources in priority order
    (each fills only cells still missing); lagged assets.
 2. Spine: union of (unit, year) keys of the emissions panel, financials and the EU panel;
    universe attributes (jurisdiction, cohort, sector) joined on.
 3. Emissions: the emissions panel (Scope 1/2/3, SpendShare, assurance text), category
    attrition from Scope 3 category disclosures, EU Scope 1/2 and energy as fallback.
 4. Optional fallbacks: OSI Scope 1/2/3; CDP report-parsed values; ESRS iXBRL tags.
 5. Regime from the study's rules (if given); ex-ante carbon-exposure split.
 6. Optional joins: facility energy (NGER), grid intensity (Ember), floor area (EPRA).
 7. Scope 1 carried forward; disclosed Scope 3; physical Scope 3 benchmark.
 8. Assurance flags with report- and XBRL-parsed overrides.
 9. Study overlays (any further firm-year files), in the order listed.

Every file name, column, priority and rule is a `PanelRecipe` field; the defaults are the
file names the carbon-accounting sources write. A missing or empty optional file skips its step.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from causaterra.core.regime import code_regime
from causaterra.packs.carbon_accounting.assurance import assurance_indicators
from causaterra.packs.carbon_accounting.exposure import ex_ante_intensity_split
from causaterra.packs.carbon_accounting.scope3 import (
    DEFAULT_ENERGY_FACTOR,
    category_attrition_rate,
    mean_conversion_factor,
    physical_scope3_benchmark,
)

FIN_COLUMNS = ["totalAssets", "totalRevenue", "roa", "leverage", "capex_intensity", "rnd_intensity"]
ASSUR_FLAGS = ["Assur_Reasonable", "Assur_Limited", "Assur_Big4", "Assur_Engineering"]


@dataclass
class FinancialBackfill:
    """
    A financials source that fills cells still missing after earlier sources.

    The file has columns `{prefix}_{name}`. `columns` are copied as given; `ratios` maps a
    ratio name to the numerator it is computed from over `{prefix}_totalAssets`.
    `zero_assets="positive"` defines a ratio only for positive assets; `"nonzero"` only
    treats zero assets as missing. `require_keys=False` skips the unit/year column check.
    """

    file: str
    prefix: str
    columns: Sequence[str] = ("totalAssets", "totalRevenue")
    ratios: Mapping[str, str] = field(default_factory=dict)
    zero_assets: str = "positive"
    require_keys: bool = True


DEFAULT_BACKFILLS: tuple[FinancialBackfill, ...] = (
    FinancialBackfill("edgar_historical_financials.csv", "edgar", columns=FIN_COLUMNS, require_keys=False),
    FinancialBackfill("wikidata_historical_financials.csv", "wd", ratios={"roa": "netIncome"}),
    FinancialBackfill("uk_ch_historical_financials.csv", "ch", ratios={"roa": "netIncome"}),
    FinancialBackfill("jp_edinet_historical_financials.csv", "jp", ratios={"roa": "netIncome"}),
    FinancialBackfill(
        "simfin_historical_financials.csv", "sf", zero_assets="nonzero",
        ratios={"roa": "netIncome", "leverage": "totalDebt", "capex_intensity": "capEx", "rnd_intensity": "rndExpense"},
    ),
    FinancialBackfill(
        "br_dados_historical_financials.csv", "br", zero_assets="nonzero",
        ratios={"roa": "netIncome", "leverage": "totalDebt"},
    ),
)


@dataclass
class Overlay:
    """
    A further firm-year file merged onto the panel. `max_columns` already in the panel
    become the elementwise maximum of both (missing as 0, as integers); `coalesce` maps a
    panel column to overlay columns that fill its missing cells.
    """

    file: str
    max_columns: Sequence[str] = ()
    coalesce: Mapping[str, Sequence[str]] = field(default_factory=dict)


@dataclass
class PanelRecipe:
    processed_dir: Path
    universe: Path
    regime_rules: Any = None  # rule table for code_regime (DataFrame, path or list); None: no Regime column
    ex_ante_base_years: Sequence[int] = (2018, 2019)
    unit_col: str = "ticker"
    time_col: str = "year"
    financials: str = "free_firm_financials_panel.csv"
    backfills: Sequence[FinancialBackfill] = DEFAULT_BACKFILLS
    emissions_panel: str = "nzdpu_firm_year_panel.csv"
    scope3_categories: str = "nzdpu_scope3_categories.csv"
    eu_panel: str = "eu_osf_esg_panel_clean.csv"
    osi_panel: str | None = "osi_firm_year_panel.csv"
    cdp_pdf_summary: str | None = "cdp_pdf_firm_year_summary.csv"
    esrs_ixbrl: str | None = "eu_esrs_ixbrl_extracted.csv"
    nger: str | None = "au_nger_firm_energy.csv"
    grid_intensity: str | None = "ember_grid_intensity.csv"
    floor_area: str | None = "reit_epra_floor_area.csv"
    multipliers: str | None = "exiobase_2024_leontief_benchmarks.csv"
    multiplier_cols: tuple[str, str, str, str] = (
        "jurisdiction", "sector_group", "leontief_upstream_mult_2024", "leontief_tco2e_per_mwh_2024",
    )
    multiplier_label: str = "exiobase_2024_leontief"
    energy_factors: str | None = "uk_desnz_2026_factors.csv"
    scope1_carry_forward: int = 2
    assurance_match: str = "substring"
    overlays: Sequence[Overlay] = ()
    restrict_to_universe: bool = True  # keep only the universe's units (the sources may cover more)

    def path(self, name: str | None) -> Path | None:
        return None if name is None else self.processed_dir / name


def _usable(path: Path | None) -> bool:
    return path is not None and path.exists() and path.stat().st_size > 10


def _dedupe(df: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    return df.sort_values(keys).drop_duplicates(keys)


def _apply_backfill(fin: pd.DataFrame, src: FinancialBackfill, path: Path, keys: list[str]) -> pd.DataFrame:
    df = pd.read_csv(path)
    if df.empty or (src.require_keys and not set(keys).issubset(df.columns)):
        return fin
    unit, year = keys
    p = src.prefix
    df[year] = df[year].astype(int)
    assets = f"{p}_totalAssets"
    if src.zero_assets == "positive":
        for ratio, num in src.ratios.items():
            n = f"{p}_{num}"
            df[f"{p}_{ratio}"] = (
                np.where(df[assets] > 0, df[n] / df[assets], np.nan)
                if (n in df.columns and assets in df.columns) else np.nan
            )
    elif src.zero_assets == "nonzero":
        denom = df[assets].replace(0, np.nan) if assets in df.columns else np.nan
        for ratio, num in src.ratios.items():
            n = f"{p}_{num}"
            df[f"{p}_{ratio}"] = df[n] / denom if n in df.columns else np.nan
    else:
        raise ValueError(f"zero_assets must be 'positive' or 'nonzero', got {src.zero_assets!r}")

    fill = list(dict.fromkeys([*src.columns, *src.ratios]))
    df = df.rename(columns={f"{p}_{c}": c for c in fill})
    if src.require_keys:
        keep = [c for c in [*keys, *fill] if c in df.columns]
    else:
        keep = [*keys, *fill]
    suffix = f"_{p}"
    fin = fin.merge(df[keep], on=keys, how="outer", suffixes=("", suffix))
    for col in [c for c in fill if f"{c}{suffix}" in fin.columns]:
        fin[col] = fin[col].combine_first(fin[f"{col}{suffix}"])
        fin = fin.drop(columns=[f"{col}{suffix}"])
    return _dedupe(fin, keys)


def build_financials(recipe: PanelRecipe) -> pd.DataFrame:
    """Base financials with backfills applied in order, plus `Assets_t_minus_1`."""
    unit, year = recipe.unit_col, recipe.time_col
    keys = [unit, year]
    fin = pd.read_csv(recipe.path(recipe.financials))
    fin = fin.rename(columns={"fiscal_year": year})
    fin = fin.dropna(subset=[year]).copy()
    fin[year] = fin[year].astype(int)
    fin = _dedupe(fin, keys)
    for src in recipe.backfills:
        path = recipe.path(src.file)
        if _usable(path):
            fin = _apply_backfill(fin, src, path, keys)
    fin["Assets_t_minus_1"] = fin.groupby(unit)["totalAssets"].shift(1)
    return fin


def _merge_cdp_pdf(panel: pd.DataFrame, path: Path, keys: list[str]) -> pd.DataFrame:
    cdp = pd.read_csv(path)
    if cdp.empty or not set(keys).issubset(cdp.columns):
        return panel
    wanted = [*keys, "S3_disclosed_cat_sum", "SpendShare_base", "S1_disclosed", "pdf_energy_mwh", "pdf_car", *ASSUR_FLAGS]
    cdp = cdp[[c for c in wanted if c in cdp.columns]].rename(
        columns={
            "S3_disclosed_cat_sum": "pdf_s3_sum",
            "SpendShare_base": "pdf_spendshare",
            "S1_disclosed": "pdf_s1",
            **{f: f"pdf_{f.lower()}" for f in ASSUR_FLAGS},
        }
    )
    panel = panel.merge(cdp.drop_duplicates(keys), on=keys, how="left")
    panel["total_s3_emissions_ghg"] = panel["total_s3_emissions_ghg"].combine_first(panel["pdf_s3_sum"])
    panel["SpendShare_base"] = panel["SpendShare_base"].combine_first(panel["pdf_spendshare"])
    for target, src in [("S1_tco2e", "pdf_s1"), ("energy_total_mwh", "pdf_energy_mwh"), ("CAR", "pdf_car")]:
        if src in panel.columns:
            panel[target] = panel[target].combine_first(panel[src])
    return panel


def _merge_esrs_ixbrl(panel: pd.DataFrame, path: Path, keys: list[str]) -> pd.DataFrame:
    xbrl = pd.read_csv(path)
    if xbrl.empty or "concept" not in xbrl.columns:
        return panel
    unit, year = keys
    xbrl[year] = pd.to_datetime(xbrl["period_end"], errors="coerce").dt.year

    def _first_value(pattern: str, name: str) -> pd.DataFrame | None:
        sub = xbrl[xbrl["concept"].str.contains(pattern, case=False, na=False)].copy()
        sub[name] = pd.to_numeric(sub["value"], errors="coerce")
        return None if sub.empty else sub.groupby(keys, as_index=False)[name].first()

    for pattern, name, target in [
        ("GrossScope1", "xbrl_s1", "S1_tco2e"),
        ("GrossScope2", "xbrl_s2", "S2_lb_tco2e"),
        ("GrossScope3", "xbrl_s3", "total_s3_emissions_ghg"),
    ]:
        agg = _first_value(pattern, name)
        if agg is not None:
            panel = panel.merge(agg, on=keys, how="left")
            panel[target] = panel[target].combine_first(panel[name])

    prim = _first_value("PrimaryData|Scope3.*Primary", "xbrl_prim")
    if prim is not None:
        prim["xbrl_spendshare"] = (1.0 - prim["xbrl_prim"].apply(lambda v: v / 100.0 if v > 1.0 else v)).clip(0, 1)
        panel = panel.merge(prim[[*keys, "xbrl_spendshare"]], on=keys, how="left")
        panel["SpendShare_base"] = panel["SpendShare_base"].combine_first(panel["xbrl_spendshare"])

    cats = xbrl[xbrl["concept"].str.contains(r"Scope3Category\d+", case=False, na=False, regex=True)].copy()
    cats["xbrl_cat_val"] = pd.to_numeric(cats["value"], errors="coerce")
    cats = cats[cats["xbrl_cat_val"] > 0]
    if not cats.empty:
        car = category_attrition_rate(
            cats, unit_col=unit, time_col=year, category_col="concept", value_col=None, out_col="xbrl_car"
        )
        if not car.empty:
            panel = panel.merge(car, on=keys, how="left")
            panel["CAR"] = panel["CAR"].combine_first(panel["xbrl_car"])

    for token, name in [
        ("AssuranceReasonable", "xbrl_assur_reasonable"),
        ("AssuranceLimited", "xbrl_assur_limited"),
        ("AssuranceBig4", "xbrl_assur_big4"),
        ("AssuranceEngineering", "xbrl_assur_engineering"),
    ]:
        sub = xbrl[xbrl["concept"].str.contains(token, case=False, na=False)]
        if not sub.empty:
            flags = sub.groupby(keys, as_index=False).size().rename(columns={"size": name})
            flags[name] = 1
            panel = panel.merge(flags[[*keys, name]], on=keys, how="left")
    return panel


def _merge_by(panel: pd.DataFrame, path: Path | None, keys: list[str], columns: list[str] | None = None) -> pd.DataFrame:
    if not _usable(path):
        return panel
    df = pd.read_csv(path)
    if df.empty or not set(keys).issubset(df.columns):
        return panel
    df[keys[-1]] = df[keys[-1]].astype(int)
    if columns is not None:
        df = df[[*keys, *columns]]
    return panel.merge(df.drop_duplicates(keys), on=keys, how="left")


def _apply_overlay(panel: pd.DataFrame, ov: Overlay, path: Path, keys: list[str]) -> pd.DataFrame:
    df = pd.read_csv(path)
    if df.empty or not set(keys).issubset(df.columns):
        return panel
    df[keys[-1]] = df[keys[-1]].astype(int)
    df = df.drop_duplicates(keys)
    tmp = {c: f"_ov_{c}" for c in ov.max_columns if c in df.columns and c in panel.columns}
    df = df.rename(columns=tmp)
    panel = panel.merge(df, on=keys, how="left")
    for col, ov_col in tmp.items():
        panel[col] = np.maximum(
            pd.to_numeric(panel[col], errors="coerce").fillna(0),
            pd.to_numeric(panel[ov_col], errors="coerce").fillna(0),
        ).astype(int)
        panel = panel.drop(columns=[ov_col])
    for target, sources in ov.coalesce.items():
        for src in sources:
            if src in panel.columns and target in panel.columns:
                panel[target] = panel[target].combine_first(panel[src])
    return panel


def assemble_panel(recipe: PanelRecipe) -> pd.DataFrame:
    """Build the firm-year panel described by `recipe` (see the module docstring)."""
    unit, year = recipe.unit_col, recipe.time_col
    keys = [unit, year]
    uni = pd.read_csv(recipe.universe)
    fin = build_financials(recipe)

    em = pd.read_csv(recipe.path(recipe.emissions_panel))
    em = em.rename(columns={"reporting_year": year}).dropna(subset=[year]).copy()
    em[year] = em[year].astype(int)
    em = em.sort_values([unit, year, "filing_year"]).drop_duplicates(keys, keep="last")
    car = category_attrition_rate(pd.read_csv(recipe.path(recipe.scope3_categories))).rename(
        columns={"reporting_year": year}
    )
    eu = pd.read_csv(recipe.path(recipe.eu_panel))
    eu[year] = eu[year].astype(int)

    spine = pd.concat([em[keys], fin[keys], eu[keys]], ignore_index=True).drop_duplicates()
    if recipe.restrict_to_universe:
        spine = spine[spine[unit].isin(set(uni[unit]))]
    panel = spine.merge(uni, on=unit, how="left")
    panel = panel.merge(
        fin[[*keys, "totalAssets", "Assets_t_minus_1", "totalRevenue", "roa", "leverage",
             "capex_intensity", "rnd_intensity", "tobins_q", "ann_equity_vol_5y"]],
        on=keys, how="left",
    )
    panel = panel.merge(em.drop(columns=["company_hint", "jurisdiction", "cohort_role"], errors="ignore"), on=keys, how="left")
    panel = panel.merge(car, on=keys, how="left")
    panel = panel.merge(
        eu[[*keys, "scope1_tco2e", "scope2_loc_tco2e", "energy_total_mwh", "gov_climate_remun_pct", "scope1_tco2e_scale_flag"]],
        on=keys, how="left",
    )
    panel["S1_tco2e"] = panel["total_s1_emissions_ghg"].combine_first(panel["scope1_tco2e"])
    panel["S2_lb_tco2e"] = panel["total_s2_lb_emissions_ghg"].combine_first(panel["scope2_loc_tco2e"])

    osi = recipe.path(recipe.osi_panel)
    if _usable(osi):
        o = pd.read_csv(osi)
        if not o.empty and set(keys).issubset(o.columns):
            o = _dedupe(o, keys)
            panel = panel.merge(o[[*keys, "osi_scope1", "osi_scope2_lb", "osi_scope3"]], on=keys, how="left")
            panel["S1_tco2e"] = panel["S1_tco2e"].combine_first(panel["osi_scope1"])
            panel["S2_lb_tco2e"] = panel["S2_lb_tco2e"].combine_first(panel["osi_scope2_lb"])
            panel["total_s3_emissions_ghg"] = panel["total_s3_emissions_ghg"].combine_first(panel["osi_scope3"])

    cdp = recipe.path(recipe.cdp_pdf_summary)
    if _usable(cdp):
        panel = _merge_cdp_pdf(panel, cdp, keys)
    xb = recipe.path(recipe.esrs_ixbrl)
    if _usable(xb):
        panel = _merge_esrs_ixbrl(panel, xb, keys)

    rules = recipe.regime_rules
    if rules is not None:
        panel["Regime"] = code_regime(panel, rules, jurisdiction_col="jurisdiction", time_col=year)

    earliest_assets = fin.groupby(unit)["totalAssets"].first()
    panel = ex_ante_intensity_split(
        panel, base_years=recipe.ex_ante_base_years, unit_col=unit, time_col=year, denominator=earliest_assets
    )

    nger = recipe.path(recipe.nger)
    if _usable(nger):
        before = set(panel.columns)
        panel = _merge_by(panel, nger, keys)
        if set(panel.columns) != before:
            panel["energy_total_mwh"] = panel["energy_total_mwh"].combine_first(panel["nger_energy_mwh"])
            panel["S1_tco2e"] = panel["S1_tco2e"].combine_first(panel["nger_scope1_tco2e"])
            panel["S2_lb_tco2e"] = panel["S2_lb_tco2e"].combine_first(panel["nger_scope2_tco2e"])
    panel = _merge_by(panel, recipe.path(recipe.grid_intensity), ["jurisdiction", year])
    panel = _merge_by(panel, recipe.path(recipe.floor_area), keys, ["reit_floor_area_m2"])

    panel = panel.sort_values(keys).reset_index(drop=True)
    panel["S1_tco2e"] = panel["S1_tco2e"].fillna(
        panel.groupby(unit)["S1_tco2e"].ffill(limit=recipe.scope1_carry_forward)
    )
    panel["S3_disclosed_matched"] = panel["total_s3_emissions_ghg"]

    factors = recipe.path(recipe.energy_factors)
    energy_factor = (
        mean_conversion_factor(pd.read_csv(factors, low_memory=False))
        if factors is not None and factors.exists() else DEFAULT_ENERGY_FACTOR
    )
    mult = recipe.path(recipe.multipliers)
    panel = physical_scope3_benchmark(
        panel,
        multipliers=pd.read_csv(mult) if mult is not None and mult.exists() else None,
        multiplier_cols=recipe.multiplier_cols,
        multiplier_label=recipe.multiplier_label,
        energy_factor=energy_factor,
    )
    panel = assurance_indicators(
        panel,
        match=recipe.assurance_match,
        also_from={f: [f"pdf_{f.lower()}", f"xbrl_{f.lower()}"] for f in ASSUR_FLAGS},
    )

    for ov in recipe.overlays:
        path = recipe.path(ov.file)
        if _usable(path):
            panel = _apply_overlay(panel, ov, path, keys)
    return panel


__all__ = ["DEFAULT_BACKFILLS", "FinancialBackfill", "Overlay", "PanelRecipe", "assemble_panel", "build_financials"]
