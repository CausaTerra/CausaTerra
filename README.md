# CausaTerra

A reusable Python framework for causal and life-cycle sustainability research in four fields: **carbon accounting, climate, GreenOps, and life cycle sustainability assessment (LCSA)**.

CausaTerra holds methods only: estimators, metric definitions, table builders and provenance. It contains no study data. Each study keeps its own config, data and outputs in its own folder and pins a CausaTerra version.

## Status

Pre-release (`0.1.0.dev0`). The import package is `causaterra`.

- **Analyses** (`causaterra.analyses`): reusable table builders (`descriptives`, `coverage`, `did`, `psm`, `eb_balance`, `event_study`, `moderation`, `placebo_loo`, `heckman`, `leadlag`, `iv`). A study lists them by name; you can register your own.
- **Domain packs** (`causaterra.packs`): metrics with inputs, units, pillar and sign direction, plus named table sets (presets). `carbon_accounting` is available; `climate`, `greenops` and `lcsa` are planned.
- **Provenance**: every run writes `run_manifest.json` (SHA-256 of inputs, config and outputs, seed, sample attrition, the tables produced) and `replication_report.md`.
- **Golden-file test** (`tests/test_golden.py`): two synthetic cases lock all 13 `carbon_accounting` tables to 1e-9, so a refactor that changes any number fails.
- **Next:** entity keys and data licences in the manifest; Callaway–Sant'Anna, imputation and joint multi-outcome estimators; the `climate`, `greenops` and `lcsa` packs.

## Using CausaTerra from a study

A study folder looks like this; CausaTerra is installed into the study's environment and never reads or writes outside it:

```text
my_study/
├── study.yaml        # panel keys and the tables to produce
├── data/
│   ├── raw/          # files read by local data adapters (default location)
│   └── panel.csv     # the study's assembled panel
└── outputs/          # tables, figures, run_manifest.json, replication_report.md
```

```powershell
uv pip install -e D:\path\to\CausaTerra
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

`assurance_indicators(match="word")` uses word-boundary matching, which avoids false positives such as "ey" in "survey" (the default substring rule keeps earlier results reproducible).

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

## Licence

MIT. See [LICENSE](LICENSE).
