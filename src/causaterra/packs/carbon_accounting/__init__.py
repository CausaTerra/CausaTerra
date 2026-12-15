"""
causaterra.packs.carbon_accounting
Carbon-accounting pack.

Panel assembly (plain functions; a study calls them while building its panel):
- scope3: `category_attrition_rate` (CAR), `physical_scope3_benchmark`
  (S3_physical_matched), `mean_conversion_factor`
- assurance: `assurance_indicators` (Assur_Reasonable / Limited / Big4 / Engineering)
- exposure: `ex_ante_intensity_split` (HighPhysCarbon_ex_ante)
- market_proxies: `add_market_proxies` (cost-of-equity, distance-to-default and ROA-dispersion proxies with t+1 leads)
- grid_intensity, nger_link, floor_area: `jurisdiction_grid_intensity` (Ember), `link_nger_firms` (NGER), `reit_floor_area`
  (the optional joins the panel recipe reads)
- open_answers: `open_wikirate_answers` (the `wikirate_answers` rows that may go into a public deposit)
Regime coding is field-general: `causaterra.core.regime.code_regime`.

Metrics (registered; computed by a study for the columns it uses):
- `carbon_measurement_wedge` (CMW, Delta_S3), `ln_assets` (ln_Assets)

Tables: the `carbon_accounting` preset (`tables.py`).
"""

from causaterra.analyses.presets import register_preset
from causaterra.packs.carbon_accounting import sources, tables
from causaterra.packs.carbon_accounting.assurance import assurance_indicators
from causaterra.packs.carbon_accounting.exposure import ex_ante_intensity_split
from causaterra.packs.carbon_accounting.floor_area import reit_floor_area
from causaterra.packs.carbon_accounting.grid_intensity import jurisdiction_grid_intensity
from causaterra.packs.carbon_accounting.market_proxies import add_market_proxies
from causaterra.packs.carbon_accounting.nger_link import link_nger_firms
from causaterra.packs.carbon_accounting.metrics import compute_cmw, compute_ln_assets, compute_measurement_wedge
from causaterra.packs.carbon_accounting.open_answers import open_wikirate_answers
from causaterra.packs.carbon_accounting.scope3 import (
    category_attrition_rate,
    mean_conversion_factor,
    physical_scope3_benchmark,
)

register_preset("carbon_accounting", tables)

__all__ = [
    "add_market_proxies",
    "assurance_indicators",
    "category_attrition_rate",
    "compute_cmw",
    "compute_ln_assets",
    "compute_measurement_wedge",
    "ex_ante_intensity_split",
    "jurisdiction_grid_intensity",
    "link_nger_firms",
    "mean_conversion_factor",
    "open_wikirate_answers",
    "physical_scope3_benchmark",
    "reit_floor_area",
    "sources",
    "tables",
]
