<h1 align="center">CausaTerra</h1>

<p align="center">
  <b>An open, multi-scale sustainability data warehouse and evaluation engine.</b><br>
  Fetch free data, link it by open identifiers, assemble analysis panels, run the estimators, and record the provenance of every number.
</p>

<p align="center">
  <a href="https://doi.org/10.5281/zenodo.25237748"><img alt="DOI" src="https://zenodo.org/badge/DOI/10.5281/zenodo.25237748.svg"></a>
  <a href="https://github.com/CausaTerra/CausaTerra/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/CausaTerra/CausaTerra/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/python-3.11%20%7C%203.12-blue">
  <a href="LICENSE"><img alt="Licence: MIT" src="https://img.shields.io/badge/licence-MIT-green"></a>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#data-sources">Data sources</a> ·
  <a href="#data-licences-and-governance">Licences</a> ·
  <a href="#roadmap">Roadmap</a> ·
  <a href="#citing-causaterra">Cite</a>
</p>

---

## Why CausaTerra

Sustainability research spans several scales, and each study usually rebuilds the same plumbing by hand: registry lookups, emission-factor tables, filings scrapers, and ad hoc panel assembly. Paid platforms (WRDS, Bloomberg, Refinitiv, CDP, I/B/E/S) cover some of this, but not everyone has access.

CausaTerra does that work once, in one place, from **free and open-access sources**. It links four scales through shared open identifiers and a common provenance layer:

| Scale | Field | Typical unit | Typical method |
|---|---|---|---|
| Corporate | **Carbon accounting** | firm-year | panel causal inference (DiD, IV) |
| Physical / geospatial | **Climate** | facility-year, asset-year | exposure and shock designs, spatial inference |
| Operational / digital | **GreenOps** | service-day, region-hour | high-frequency rollups, reversible interventions |
| Value chain | **Life cycle sustainability assessment (LCSA)** | product, sector | input-output (Leontief) and multi-criteria analysis |

These fields do not all run difference-in-differences. What they share is the data and the pitfalls: the same registries, grid and emission-factor tables, and the same cross-scale errors (look-ahead in ownership links, averaged ratios, spend-driven co-movement). CausaTerra handles those centrally.

## Highlights

- **Open-data warehouse.** A registry of fetchers for free sources, writing raw and processed tables into a local data home, with SHA-256 hashes in a catalog.
- **Linked entity spine.** Parquet tables for firms, facilities, grid regions, sectors and cloud regions, keyed by LEI, ISIN/FIGI, ISO 3166 and NACE/ISIC codes, with interval-dated links so ownership is never looked up from the future.
- **Ratio-safe rollups.** Cross-grain aggregation (`sum`, `weighted_mean`, `ratio_of_sums`, with `min_coverage`) so averaged ratios are not mistaken for ratios of sums.
- **Unit guard.** Where a column `<column>_unit` (or `RollupRule.unit_cols`) declares units or currencies, a roll-up that would mix them in one group raises `UnitError`, and the result carries `<out_col>_unit`. `convert_units` converts between `kgCO2e`, `tCO2e` and `ktCO2e`, or `kWh`, `MWh`, `GJ` and `TJ`. A mismatch with no declared unit is not detected.
- **Licence governance built in.** Every source declares `open`, `fetch_only` or `proprietary`; a public deposit redacts what it may not redistribute and ships verification hashes and rebuild commands.
- **Declarative studies.** One `StudySpec` v2 YAML runs causal designs (`absorbing_binary`, `on_off`, `continuous_dose`) or non-causal cross-sectional assessments.
- **Built-in econometrics.** NumPy/SciPy estimators: two-way fixed effects with two-way clustered (Cameron-Gelbach-Miller) standard errors, Webb six-point wild cluster bootstrap, entropy balancing, propensity-score matching, Heckman selection and 2SLS.
- **Provenance for every number.** Each run writes `run_manifest.json` and `replication_report.md`.
- **Regression-locked.** Two synthetic cases pin all 13 carbon-accounting tables to 1e-9, so a refactor that changes any number fails CI.

## Maturity

| Pack | State |
|---|---|
| Core (entity spine, rollups, licences, provenance, `StudySpec` v2) | Implemented, field-agnostic |
| `carbon_accounting` | Implemented and regression-tested (sources, derivations, 13 golden tables) |
| `lcsa` | Planned (`v0.3.0`): Leontief/MRIO engine, fixed-reference TOPSIS, SMAA |
| `climate` | Planned (`v0.4.0`): facility hazard exposure, continuous-dose DiD, spatial SEs |
| `greenops` | Planned (`v0.5.0`): SCI, grid-intensity wedge, GenAI query carbon and water |

Version `0.1.1`. The import package is `causaterra`.

## How it works

```mermaid
flowchart LR
    A["Free and open sources<br/>registries, filings,<br/>emissions, factors"] --> B["Data home<br/>raw/ + processed/<br/>+ catalog.json"]
    B --> C["Panel assembly<br/>(per field pack)"]
    C --> D["Study extract<br/>(the study's own folder)"]
    D --> E["Estimators<br/>DiD, event study, IV, ..."]
    E --> F["Tables + provenance<br/>run_manifest.json<br/>replication_report.md"]
```

The repository holds **code only**. Fetched data lives in the data home (git-ignored), and each study keeps its own config, extracted panel and outputs in its own folder.

| Layer | Package | Role |
|---|---|---|
| Warehouse | `causaterra.warehouse` | Source registry, fetchers, data home, Parquet entity spine, extract |
| Core | `causaterra.core` | `StudySpec`, study runner, metric lineage, keys and rollups, licences, manifests |
| Analyses | `causaterra.analyses` | Table builders: descriptives, coverage, DiD, PSM, event study, moderation, placebo, Heckman, lead-lag, IV |
| Estimators | `causaterra.econometrics` | Fixed effects, clustered and bootstrap inference, balancing, matching, selection, IV |
| Packs | `causaterra.packs` | Field-specific sources, derivations and table presets |

## Quickstart

Requires Python 3.11 or 3.12.

```powershell
uv venv --python 3.12
uv pip install -e ".[dev,plot]"
.venv\Scripts\python -m pytest -q
.venv\Scripts\python examples\quickstart_synthetic.py   # synthetic data, offline
```

Fetch open data and list what is available:

```powershell
causaterra-ingest --list
causaterra-ingest --sources eu_osf,eu_osf_clean
causaterra-ingest --sources yfinance_earnings_history --universe study\data\universe.csv
causaterra-ingest --offline          # rebuild processed tables from what is already downloaded
```

Some sources need a personal key or account (for example `OSI_API_KEY`, `FRED_API_KEY`, `DART_API_KEY`, `NZDPU_*`). Put them in the data home's `.env`; the source reports which one is missing and never writes a key to disk or to a message.

## Using CausaTerra from a study

A study folder holds only what is specific to the study; the data comes from the data home.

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
causaterra-verify --manifest outputs\run_manifest.json --rerun   # also recompute the tables
```

Paths in `study.yaml` are relative to the file's own folder. In Python:

```python
import causaterra as ct

spec = ct.StudySpec.from_yaml("study.yaml")
result = ct.Study(spec).run(panel_path="data/panel.csv")
result.export("outputs/")
```

### Any other study

List the analyses directly; term names follow the columns you name. Explicit `analyses` run after a preset's tables, so the two combine. A `table` or `figure` setting is a file name in the output folder, not a path: `/`, `\`, `:` and a leading `.` are refused.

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

Already have a clean panel? You can skip ingest and extract.

```yaml
panel: my_panel.csv
out_dir: outputs
analyses:
  - {name: did, outcomes: [CMW]}   # your outcome column; CMW is derived by the carbon pack
```

```powershell
causaterra-run --config study.yaml
```

The defaults expect `ticker`, `year`, `jurisdiction`, `sector` and `Regime` columns. Other names can be set in the config.

## Carbon accounting pack

`preset: carbon_accounting` builds `descriptive_stats`, `coverage`, `stacked_did`, `event_study` (+ `event_study_primary` and a figure), `psm_robustness`, `moderation`, `eb_robustness`, `eb_balance`, `placebo_loo`, `heckman`, `leadlag` and `iv_2sls`. Every column it uses is an option with a carbon-accounting default:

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

The pack also derives variables while a study builds its panel. These are plain functions; the study supplies its own tables:

| Function | Produces |
|---|---|
| `causaterra.core.code_regime(panel, rules)` | Regulatory regime per unit-year from a rule table |
| `ex_ante_intensity_split(panel, base_years=...)` | `HighPhysCarbon_ex_ante`: pre-period (S1+S2)/assets above the median |
| `physical_scope3_benchmark(panel, multipliers=...)` | `S3_physical_matched`: energy × factor + Scope 1 × upstream multiplier |
| `category_attrition_rate(categories)` | `CAR`: share of last year's Scope 3 categories dropped |
| `assurance_indicators(panel)` | `Assur_Reasonable`, `Assur_Limited`, `Assur_Big4`, `Assur_Engineering` |
| `add_market_proxies(panel, rf)` | Cost-of-equity, distance-to-default and ROA-dispersion proxies with t+1 leads |
| `jurisdiction_grid_intensity(table, areas)` | Grid intensity by jurisdiction and year from `ember_yearly_electricity` |
| `link_nger_firms(corporations, universe)` | NGER energy and Scope 1 and 2 per firm-year, linked by ABN or unique exact name |
| `reit_floor_area(tickers, pdf_dir=, esef_dir=)` | Candidate REIT floor areas (m2) read from staged reports |
| `open_wikirate_answers(answers)` | The `wikirate_answers` rows that may go into a public deposit |

`assurance_indicators(match="word")` uses word-boundary matching, which avoids false positives such as "ey" in "survey" (the default substring rule keeps earlier results reproducible).

## Data sources

Free and open data is fetched into the data home (`data/` in a source checkout; see [data/README.md](data/README.md)), turned into normalised tables, and assembled into panels that studies extract with `causaterra-extract`.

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
| `kr_dart_financials` | Korea's Open DART: key accounts of annual reports of listed companies (assets, liabilities, equity, revenue, operating and net income), first-reported and latest values; needs your own `DART_API_KEY`; run live for four large firms | API (`fetch_only`) |
| `no_brreg_accounts` | Norway's Brønnøysund Register Centre: unit record (organisation form, NACE, employees, group, bankruptcy) and key figures of the last three years of annual accounts, consolidated and company, in the filing currency; no key needed | API (`open`, NLOD) |
| `corporate_report_links` | Addresses of CDP, climate, sustainability and annual report PDFs on firms' own websites (site from the universe or Wikidata); obeys robots.txt, stops at refusals, downloads no PDF; partial coverage | Crawl (`fetch_only`) |
| `report_pdf_register` | Where each PDF read by `report_pdfs` came from: source address, date, SHA-256, licence note (`stage_report_pdf` adds them) | Local files (`open`) |
| `report_download_queue` | ASX and HKEX firm-years whose reports you download by hand, as their terms bar robots without consent; `stage_downloaded` records the files; no request is made | `--universe` with `year` (`open`) |
| `br_cvm_financials` | Brazil's CVM consolidated annual statements (assets, debt, equity, revenue, net income), 2010 to 2024, from M. Perlin's copy on Harvard Dataverse; link firms by `cnpj`, `cd_cvm`, ticker (with the CVM registration tables from the [cvmdata mirror](https://github.com/SidneyBissoli/cvmdata), ODbL) or exact name | `raw/br_cvm_financials/`, downloaded by hand (`open`) |
| `wikirate_answers` | WikiRate answers (GRI, SBTi, Net Zero Tracker, Commons, GreenDex) with a per-row `license_confidence` (`sourced`, `label_trusted`, `unverified`, `upstream_restricted`); WikiRate's CC BY label covers its hosting, not upstream terms. Company identifiers (LEI, ISIN, CIK) are crowd-sourced and some records carry another firm's identifier, so do not join on them alone | API (`open`, filter with `open_wikirate_answers`) |
| `nzdpu_emissions` | NZDPU company emissions; its terms are non-commercial with no bulk export, so it stays local | API, `--universe` (`fetch_only`) |
| `osi_emissions` | Open Sustainability Index emissions (CC BY-SA 4.0); needs your own `OSI_API_KEY`; not yet run live | API, `--universe` (`open`) |
| `us_treasury_10y` | FRED DGS10 annual mean of the 10-year Treasury yield; needs your own `FRED_API_KEY`; carries FRED's required notice | API (`open`) |
| `ember_yearly_electricity` | Ember yearly electricity data, total generation, CC BY 4.0 | downloaded |
| `au_nger_registered_corporations` | Clean Energy Regulator NGER by registered corporation, 2018-19 onwards, CC BY 4.0 | downloaded |
| `climate_trace_facilities` | Climate TRACE v6 asset-level emissions for the universe's countries; rows with `external_terms` come from external datasets | API, `--universe` (`open`) |

Staged sources name the file they need and where to get it when it is missing.

## Data licences and governance

CausaTerra shares **code, not data**. Each user fetches into their own data home, and the catalog's SHA-256 hashes show whether two users hold the same inputs.

| Tier | Meaning | In a public deposit |
|---|---|---|
| `open` | Redistribution allowed with attribution (e.g. GLEIF, Ember, NGER, CC BY sources) | Included |
| `fetch_only` | Free to fetch, but terms do not allow redistribution (e.g. NZDPU, `yfinance`, Korea's Open DART) | Redacted; rebuild command shipped |
| `proprietary` | Paid or licensed overlay supplied by the user | Never included |

A public deposit also gets `<stem>_public.datapackage.json`, a [Frictionless data package](https://datapackage.org) description of the public panel: column types, sources and, when the firm and year columns identify each row, a primary key. It declares no licence for the package as a whole.

Three things to know when using third-party aggregators:

- **An open label is not always the original publisher's licence.** `wikirate_answers` carries a per-row `license_confidence` (`sourced`, `label_trusted`, `unverified`, `upstream_restricted`); filter with `open_wikirate_answers` before a deposit.
- **Share-alike applies.** Values from CC BY-SA sources (for example `osi_emissions`) carry the same licence into anything you adapt from them.
- **Do not join on WikiRate identifiers alone.** WikiRate company records are crowd-sourced, and some carry another firm's LEI, ISIN or CIK (sometimes as the only record holding it, so a unique match does not prove the link is right). Confirm each link against the company name, and leave a firm unlinked when the two disagree.

Free data also has gaps (supplier-level CDP detail, thin emerging-market financials, issue-level bond spreads, analyst revisions) and providers revise or remove records. Coverage is reported rather than hidden, and for replication you should archive a study's extracted panel with its provenance file.

## Reproducibility

- Every run writes `run_manifest.json`: SHA-256 of inputs, config and outputs, seed, sample attrition, consumed data licences, the Zenodo deposit verdict, and the tables produced. `causaterra-verify` re-checks it.
- The manifest also records the installed versions of CausaTerra's dependencies and, for `causaterra-run`, the options given.
- The files written by a run or an extract hold no local paths: a path inside the study folder is relative, one inside the data home starts with `$CAUSATERRA_HOME/`, and any other is `<external>/<file name>`. A copied study folder verifies from anywhere. The home directory, the data home and the study folder are also replaced wherever else they appear in the saved JSON. An absolute path outside those three folders that you type into a label or a column name is kept, and panel and table values are written as they are.
- `causaterra-verify` takes `--root` (study folder, when the output folder is far from it), `--home` (data home) and `--panel` (the panel file, accepted only if its hash matches). It never prints a computed hash. It refuses a manifest with a missing or unknown `schema_version`, network paths (on Windows, any path starting with `/` or `\`), dot files, output names that are not plain files and a recorded study folder that is a link. It reads only regular files, fails a manifest that records no table or artifact, and reports a config with no recorded hash as not checked; `--skip-inputs` checks only the outputs, for a study that ran from a network share. Adapter inputs are not recorded. For a manifest written by 0.1.0, recorded input paths are still followed as written, so it can report whether any non-dot file on your machine matches a hash its author chose.
- `causaterra-verify --rerun` also recomputes the tables from the recorded spec and panel and compares them: text exactly, numbers within the golden-test tolerances, chosen by the analysis that ran. Only the CSV tables are compared: the `.md` and `.tex` copies, figures and `replication_report.md` are only checked against the hashes in the manifest, which its author wrote. A re-run that compares no table fails. Different package versions are listed as warnings. It needs a 1.1 manifest and does not re-run studies that use adapters or a panel passed in memory; give `--panel` when the panel is outside the study folder and data home. A re-run executes a spec that may come from someone else, so a large `reps` can make it slow.
- `replication_report.md` summarises the run in readable form.
- CI runs offline with mocked HTTP, so it shows the code works against recorded response shapes, not that a provider behaves that way today. Manual live checks are logged with dates in [docs/DEVELOPMENT_RECORD.md](docs/DEVELOPMENT_RECORD.md).

## Repository layout

```text
src/causaterra/
├── warehouse/       source registry, fetchers, data home, entity spine, extract
├── core/            study spec and runner, metric lineage, keys and rollups, licences, manifests
├── analyses/        table builders and presets
├── econometrics.py  estimators: fixed effects, clustered and bootstrap inference, balancing, matching, selection, IV
├── packs/           carbon_accounting (implemented); lcsa, climate, greenops (planned)
├── plugins/         adapters for local or proprietary overlays
├── reporting/       replication report
└── cli.py           command-line entry points
tests/               unit tests plus golden regression tests
examples/            offline synthetic quickstart
docs/                development record and history
```

## Development

```powershell
uv venv --python 3.12
uv pip install -e ".[dev,plot]"
.venv\Scripts\python -m pytest -q
```

CI runs the suite on Ubuntu and Windows with Python 3.11 and 3.12 for every push and pull request to `main`. A change that moves any golden number fails the build.

## Roadmap

| Version | Scope |
|---|---|
| `v0.1.x` | Remaining global registries and filings onto the Parquet entity spine; full parity with the earlier collection scripts |
| `v0.2.0` | Callaway–Sant'Anna, Borusyak–Jaravel–Spiess imputation and Romano–Wolf joint multi-outcome estimators |
| `v0.3.0` | `lcsa` pack: Leontief/MRIO engine, fixed-reference TOPSIS, SMAA |
| `v0.4.0` | `climate` pack: facility hazard exposure, continuous-dose DiD, spatial SEs |
| `v0.5.0` | `greenops` pack: SCI, grid-intensity wedge, GenAI query carbon and water |
| `v1.0.0` | Documentation site, coverage benchmark, software paper |

## Citing CausaTerra

Author: John Goyena Pardiñas ([ORCID 0009-0004-1092-671X](https://orcid.org/0009-0004-1092-671X)).

Cite the software with the **concept DOI** [10.5281/zenodo.25237748](https://doi.org/10.5281/zenodo.25237748), which always resolves to the latest version. To pin an exact release, use its version DOI (v0.1.0: [10.5281/zenodo.25237749](https://doi.org/10.5281/zenodo.25237749)). Machine-readable metadata is in [CITATION.cff](CITATION.cff).

## Contributing

Issues and pull requests are welcome at [github.com/CausaTerra/CausaTerra](https://github.com/CausaTerra/CausaTerra). Please run the test suite before opening a pull request, and do not change a golden number without explaining why it should move.

## Acknowledgements and required notices

This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis.

Data providers keep their own licences and attribution requirements; each source's `attribution` field in the registry names them. The Open Sustainability Index is licensed CC BY-SA 4.0. Net Zero Tracker data is CC BY up to 2 December 2024 and CC BY-NC from 3 December 2024.

## Licence

Code: MIT. See [LICENSE](LICENSE). Data keeps the licences of its providers, as described above.
