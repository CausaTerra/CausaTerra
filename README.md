# CausaTerra

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25237748.svg)](https://doi.org/10.5281/zenodo.25237748)

An open, multi-scale sustainability data warehouse and evaluation engine. It links four scales of analysis through shared open identifiers and a common provenance layer:

| Scale | Field | Typical unit | Typical method |
|---|---|---|---|
| Corporate | **Carbon accounting** | firm-year | panel causal inference (DiD, IV) |
| Physical / geospatial | **Climate** | facility-year, asset-year | exposure and shock designs, spatial inference |
| Operational / digital | **GreenOps** | service-day, region-hour | high-frequency rollups, reversible interventions |
| Value chain | **Life cycle sustainability assessment (LCSA)** | product, sector | input-output (Leontief) and multi-criteria analysis |

These fields are not one discipline and do not all run difference-in-differences. What they share is the data and the pitfalls: the same registries, grid and emission-factor tables, and the same cross-scale errors (look-ahead in ownership links, averaged ratios, spend-driven co-movement). CausaTerra handles those once, in one place.

CausaTerra fetches free and open-access data, links it by standard identifiers, assembles analysis panels, derives the field's variables, and runs the estimators, recording the provenance of every number. It is built for researchers without institutional or paid data access (WRDS, Bloomberg, Refinitiv, CDP, I/B/E/S): one pipeline replaces the collection scripts each study would otherwise write by hand.

**Maturity.** Depth differs by field, and the table says so plainly:

| Pack | State |
|---|---|
| `carbon_accounting` | Implemented and regression-tested (sources, derivations, 13 golden tables) |
| `lcsa` | Planned (`v0.3.0`): Leontief/MRIO engine, fixed-reference TOPSIS, SMAA |
| `climate` | Planned (`v0.4.0`): facility hazard exposure, continuous-dose DiD, spatial SEs |
| `greenops` | Planned (`v0.5.0`): SCI, grid-intensity wedge, GenAI query carbon and water |

The shared core (entity spine, rollups, licence tracking, provenance, `StudySpec` v2) is field-agnostic and already runs non-carbon panels, cross-sectional studies and continuous-dose designs.

```text
free and open sources ──► data home ──► panel assembly ──► study extract ──► estimators ──► tables + provenance
 (registries, filings,     raw/ +         (per field)        (the study's      (DiD, event     run_manifest.json,
  emissions, factors)      processed/                         own folder)       study, IV...)   replication report
```

The repository holds code only. Fetched data lives in the data home (git-ignored), and each study keeps its own config, extracted panel and outputs in its own folder.

## Scope and limits

- **Universe.** The data home is designed as linked entity tables (firms, facilities, grid regions, sectors and products, cloud regions) keyed by open identifiers (LEI, ISIN/FIGI, ISO 3166 country codes, NACE/ISIC sector codes), so one fetch serves all four fields. A study selects its own firms and adds its own labels at extract time.
- **Free data has gaps.** Free sources do not replace every paid dataset. Examples: supplier-level CDP detail, thin emerging-market financials, issue-level bond spreads, analyst revisions. Coverage is reported rather than hidden.
- **Licences.** Some open data (government data, GLEIF, Wikidata, EXIOBASE, Ember) may be redistributed with attribution; other free services set terms of use that may not allow it. CausaTerra therefore shares code, not data: each user fetches into their own data home, and the catalog's SHA-256 hashes show whether two users hold the same inputs.
- **Free data changes.** Providers revise and remove records. For replication, archive the study's extracted panel with its provenance file.

## Status

Version `0.1.0`. The import package is `causaterra`.

- **Data home and multi-entity Parquet spine** (`causaterra.warehouse`, `causaterra.core.keys`): linked Parquet entity tables (`firms`, `facilities`, `grid_regions`, `sectors`, `cloud_regions`, interval-dated `entity_links`) preserving leading-zero IDs (CIK, NACE, NAICS, company numbers), ratio-safe cross-grain rollups (`sum`, `weighted_mean`, `ratio_of_sums` + `min_coverage`), a source registry (`bulk` Tier A and `--universe` `scoped` Tier B), `causaterra-ingest`, and `causaterra-extract`.
- **Three-tier licence governance & Zenodo deposit splitting** (`causaterra.core.licence`): every source and local overlay declares `open` | `fetch_only` | `proprietary`; `causaterra-extract --public-deposit` emits a Zenodo-safe public panel with restricted columns redacted alongside per-column SHA-256 verification hashes and rebuild commands.
- **Unified `StudySpec` v2 & pluggable `design:`** (`causaterra.core.spec`, `causaterra.core.study`): runs causal panel studies (`absorbing_binary`, `on_off`, `continuous_dose`) as well as non-causal cross-sectional/longitudinal assessments (`design: {type: none}`) without requiring unused dimensions.
- **Analyses** (`causaterra.analyses`): reusable table builders (`descriptives`, `coverage`, `did`, `psm`, `eb_balance`, `event_study`, `moderation`, `placebo_loo`, `heckman`, `leadlag`, `iv`). A study lists them by name; you can register your own.
- **Domain packs & metric lineage** (`causaterra.packs`, `causaterra.core.metrics`): metrics with inputs, units, pillar, sign direction, and `measurement_basis` (`physical` | `spend_scaled` | `hybrid` | `financial`) for automatic common-driver detection. `carbon_accounting` is available; `lcsa`, `climate`, and `greenops` are next.
- **Provenance**: every run writes `run_manifest.json` (SHA-256 of inputs, config and outputs, seed, sample attrition, consumed data licences, Zenodo deposit verdict, and tables produced) and `replication_report.md`.
- **Golden-file test** (`tests/test_golden.py`): two synthetic cases lock all 13 `carbon_accounting` tables to 1e-9, so a refactor that changes any number fails.
- **Next:** remaining global registries and filings (`v0.1.x` onto the Parquet entity spine); Callaway–Sant'Anna, Borusyak–Jaravel–Spiess imputation and Romano–Wolf joint multi-outcome estimators (`v0.2.0`); the `lcsa` (`v0.3.0`), `climate` (`v0.4.0`), and `greenops` (`v0.5.0`) packs.

## Using CausaTerra from a study

A study folder holds only what is specific to the study; the data comes from the data home:

```text
my_study/
├── study.yaml        # extract settings, panel keys and the tables to produce
├── data/
│   ├── universe.csv      # the study's firms and its own labels (e.g. treatment cohorts)
│   ├── regime_rules.csv  # the study's treatment schedule
│   ├── panel.csv         # written by causaterra-extract
│   └── panel.csv.provenance.json
└── outputs/          # tables, figures, run_manifest.json, replication_report.md
```

```yaml
extract:
  recipe: carbon_accounting
  universe: data/universe.csv
  regime_rules: data/regime_rules.csv
  ex_ante_base_years: [2018, 2019]
  out: data/panel.csv
```

```powershell
uv pip install -e D:\path\to\CausaTerra
causaterra-extract --config study.yaml --public-deposit
causaterra-run --config study.yaml
causaterra-verify --manifest outputs\run_manifest.json
```

Paths in `study.yaml` are relative to the file's own folder. In Python:

```python
import causaterra as ct

spec = ct.StudySpec.from_yaml("study.yaml")
result = ct.Study(spec).run(panel_path="data/panel.csv")
result.export("outputs/")
```

### Carbon accounting tables

`preset: carbon_accounting` builds the pack's table set: `descriptive_stats`, `coverage`, `stacked_did`, `event_study` (+ `event_study_primary` and a figure), `psm_robustness`, `moderation`, `eb_robustness`, `eb_balance`, `placebo_loo`, `heckman`, `leadlag` and `iv_2sls`. Every column it uses is an option with a carbon-accounting default:

```yaml
unit_col: ticker
jurisdiction_col: jurisdiction
regime_col: Regime
controls: [ln_Assets, roa, leverage]
preset: carbon_accounting
preset_options:
  outcomes: [CMW, Delta_S3]
  heterogeneity: HighPhysCarbon_ex_ante
  market_outcomes: [TobinsQ_t1]
  iv_instruments: [my_instrument]
```

The pack also derives the carbon-accounting variables while a study builds its panel. These are plain functions; the study supplies its own tables (category disclosures, multipliers, regime schedule):

| Function | Produces |
|---|---|
| `causaterra.core.code_regime(panel, rules)` | Regulatory regime per unit-year from a rule table |
| `ex_ante_intensity_split(panel, base_years=...)` | `HighPhysCarbon_ex_ante`: pre-period (S1+S2)/assets above the median |
| `physical_scope3_benchmark(panel, multipliers=...)` | `S3_physical_matched`: energy × factor + Scope 1 × upstream multiplier |
| `category_attrition_rate(categories)` | `CAR`: share of last year's Scope 3 categories dropped |
| `assurance_indicators(panel)` | `Assur_Reasonable`, `Assur_Limited`, `Assur_Big4`, `Assur_Engineering` |
| `add_market_proxies(panel, rf)` | Cost-of-equity, distance-to-default and ROA-dispersion proxies, with t+1 leads (risk-free rate from `us_treasury_10y`) |
| `jurisdiction_grid_intensity(table, areas)` | Grid intensity by jurisdiction and year from `ember_yearly_electricity` |
| `link_nger_firms(corporations, universe)` | NGER energy and Scope 1 and 2 per firm-year, linked by ABN or unique exact name |
| `reit_floor_area(tickers, pdf_dir=, esef_dir=)` | Candidate REIT floor areas (m2) read from staged reports |
| `open_wikirate_answers(answers)` | The `wikirate_answers` rows that may go into a public deposit (see the table below) |

`assurance_indicators(match="word")` uses word-boundary matching, which avoids false positives such as "ey" in "survey" (the default substring rule keeps earlier results reproducible).

### Data sources

CausaTerra fetches free and open data into its data home (`data/` in a source checkout; see [data/README.md](data/README.md)), builds normalized tables from it, and assembles panels that studies extract with `causaterra-extract`:

```powershell
causaterra-ingest --list
causaterra-ingest --sources eu_osf,eu_osf_clean
causaterra-ingest --sources yfinance_earnings_history --universe study\data\universe.csv
causaterra-ingest --offline          # rebuild processed tables from what is already downloaded
```

Carbon-accounting sources so far:

| Source | Provider | Input |
|---|---|---|
| `useeio_factors` | US EPA supply-chain GHG emission factors v1.4.0 | `reference/`, staged |
| `exiobase_classifications`, `exiobase_hiot_extensions` | EXIOBASE 3 hybrid v3.3.18 | `reference/`, staged |
| `exiobase_leontief_benchmarks` | EXIOBASE 3.11.2 (2024) Leontief GHG shares and energy intensities | `reference/`, staged |
| `uk_desnz_factors` | UK DESNZ GHG conversion factors, flat format | `reference/`, staged |
| `ipcc_efdb` | IPCC Emission Factor Database export | `reference/`, staged |
| `open_lca_physical_factors` | Physical Scope 3 factors derived from the four tables above | derived |
| `eu_osf`, `eu_osf_clean` | OSF corporate-sustainability-tracker, ESRS-aligned indicators | downloaded |
| `eu_emission_reports_benchmark` | Hugging Face `nopperl/corporate-emission-reports`, 2022 comparison | `reference/`, staged |
| `climate_trace_baselines` | Climate TRACE v6 country emissions | API |
| `esrs_ixbrl` | ESEF/ESRS annual reports; French packages from the AMF BDIF | API + `raw/esrs_ixbrl/` |
| `report_pdfs` | CDP Climate Change responses and sustainability report PDFs | `raw/report_pdfs/` (scoped) |
| `sbti_targets` | SBTi Public Target Dashboard (`sbti_scope3_target`, `sbti_net_zero`) | downloaded (`fetch_only`) |
| `fred_synthetic_oas` | FRED ICE BofA Corporate OAS indices (`BAMLC0A1CAAA`–`BAMLH0A0HYM2`) | API (`fetch_only`) |
| `public_enforcement` | US EPA ECHO & UK Environment Agency enforcement registers (`Shock_t1`) | API, `--universe` (`open`) |
| `gdelt_controversy` | GDELT DOC 2.0 / BigQuery GKG environmental media salience (`Shock_gdelt_t1`) | API, `--universe` (`open`) |
| `yfinance_earnings_history` | Historical quarterly actual vs. consensus EPS surprise (`Disp_eps_surprise_t1`) | API, `--universe` (`fetch_only`) |
| `yfinance_financials` | Yahoo Finance annual statements and prices: assets, debt, equity, income, capex, R&D, market cap, Tobin's Q, equity volatility per firm-year | API, `--universe` (`fetch_only`) |
| `wikirate_answers` | WikiRate answers (GRI, SBTi, Net Zero Tracker, Commons, GreenDex) with a per-row `license_confidence` (`sourced`, `label_trusted`, `unverified`, `upstream_restricted`); WikiRate's CC BY label covers its hosting, not upstream terms | API (`open`, filter with `open_wikirate_answers`) |
| `nzdpu_emissions` | NZDPU company emissions; its terms are non-commercial with no bulk export, so it stays local | API, `--universe` (`fetch_only`) |
| `osi_emissions` | Open Sustainability Index emissions (CC BY-SA 4.0); needs your own `OSI_API_KEY`; not yet run live | API, `--universe` (`open`) |
| `us_treasury_10y` | FRED DGS10 annual mean of the 10-year Treasury yield; needs your own `FRED_API_KEY`; carries FRED's required notice | API (`open`) |
| `ember_yearly_electricity` | Ember yearly electricity data, total generation, CC BY 4.0 | downloaded |
| `au_nger_registered_corporations` | Clean Energy Regulator NGER by registered corporation, 2018-19 onwards, CC BY 4.0 | downloaded |
| `climate_trace_facilities` | Climate TRACE v6 asset-level emissions for the universe's countries; rows with `external_terms` come from external datasets | API, `--universe` (`open`) |

Staged sources name the file they need and where to get it when it is missing.

### Any other study

List the analyses directly; term names follow the columns you name. Explicit `analyses` run after a preset's tables, so the two combine.

```yaml
unit_col: service
jurisdiction_col: region
regime_col: Rule
analyses:
  - {name: coverage, by: region}
  - {name: did, outcomes: [renewable_share]}                         # Treat_x_Post
  - {name: did, outcomes: [renewable_share], heterogeneity: HighLoad, table: did_by_load}
  - {name: event_study, outcomes: [renewable_share]}                 # pre-trend test on all leads
  - {name: placebo_loo, outcome: renewable_share, loo_col: region}
```

## Install (development)

```powershell
uv venv --python 3.12
uv pip install -e ".[dev,plot]"
.venv\Scripts\python -m pytest -q
```

## Quickstart (synthetic data, offline)

```powershell
.venv\Scripts\python examples\quickstart_synthetic.py
```

## Cite

Cite the software with the **concept DOI** [10.5281/zenodo.25237748](https://doi.org/10.5281/zenodo.25237748), which always resolves to the latest version. To pin an exact release, use its version DOI (v0.1.0: [10.5281/zenodo.25237749](https://doi.org/10.5281/zenodo.25237749)). Machine-readable metadata is in `CITATION.cff`.

## Licence

MIT. See [LICENSE](LICENSE).
