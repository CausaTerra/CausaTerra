# Spec: v0.1.x estimator parity with R tools and three pitfall examples

Tier: **T1**. It adds reference files, tests and documentation and changes no behaviour. If a comparison shows a defect,
fixing it changes reported numbers: that is **T2** and a separate work item.

## Problem and Outcome

The estimators in `src/causaterra/econometrics.py` are tested against synthetic truth and their own golden output, not
against established tools. Outcome: each one is compared with an R package in CI (without R), every difference is stated
with its cause, and three pitfall examples run in CI.

## Scope and Non-Goals

In scope: the `v0.1.x` row of section 5.1 of the local roadmap.

Not in scope: changing any estimator, comment or docstring in `econometrics.py`; Stata; speed; later releases' tools.

## What the code does that differs from the usual R defaults

Read from the code on 2026-12-16. "Probe" means run once on synthetic data that day.

| ID | Estimator | Behaviour | Consequence for parity |
|---|---|---|---|
| D1 | `fit_twoway_fe_ols` | Two-way clustered variance with no small-sample factor (`:433-436`); negative diagonal set to `1e-16` (`:437`); normal p-values (`:460`) | Match `fixest` with `K.adj = FALSE, G.adj = FALSE`; compare p-values separately |
| D2 | same, `p_wild_webb` | Unrestricted bootstrap; observed `t` uses the two-way SE, bootstrap `t` a one-way SE (`:440-458`). The comment at `:440` says "under null", which the code does not do | Equal SEs when the secondary cluster is nested in the primary (probe: ratio 1.000 in 200 draws). Differs when clusters cross |
| D3 | `restricted_wild_cluster_bootstrap_p` | Restricted, Webb, one-way; residuals are not re-projected on the fixed effects after resampling (`:563-567`) | Monte Carlo margin; may differ where fixed effects are not nested in the cluster |
| D4 | `demean_twoway_fe` | At most 40 alternating projections | Probe: matches dummy regression to about `1e-15` on unbalanced unit-time panels. Not probed with cohort effects |
| D5 | `entropy_balance_weights` | Control weights average 1, so they sum to the number of controls; the docstring says number treated (probe: 120 of 120). BFGS with default tolerance; no convergence report | Compare normalised weights. `ebal` defaults to a sum equal to the number treated and a loose `constraint.tolerance = 1`: set it tight |
| D6 | `propensity_score_match` | Logit with a `1e-4` ridge; greedy in row order; caliper times the population SD of the score | `MatchIt` needs `m.order = "data"`; its default order for a score is "largest". How it computes the SD is not stated in its manual |
| D7 | `fit_heckman_selection` | Probit with a `1e-4` ridge; the selected-case Mills ratio is also given to unselected rows that have an outcome (`:186-187`); second-stage SEs ignore that the ratio is estimated | Coefficients comparable only when the outcome is missing for unselected rows; SEs differ from `sampleSelection` by design |
| D8 | `fit_twoway_fe_iv` | No small-sample factor; first-stage F is homoskedastic, first endogenous variable only, and its degrees of freedom ignore the absorbed effects (`:654`) | F differs from `fixest` by construction; state the factor |
| D9 | event-study pre-trend F | Wald on the two-way variance, denominator df = clusters - 1 (`:464-476`) | Compare with `fixest::wald` under the same variance |

D2, D5 (docstring), D7 and D8 are candidates for correction in a separate work item. Nothing here changes them.

## Requirements

- **R1** Committed reference results, with tool, version and generating script, compared in CI without R.
- **R2** Every difference is either removed by matching R settings or asserted as a stated relationship.
- **R3** Three pitfall examples with a known true value, run in CI.
- **R4** One "I want to... / Start here" table.

## Acceptance Criteria

- **AC1** (R1) Given CI without R, when the tests run, then each of `fit_twoway_fe_ols` (coefficients and SEs),
  `fit_twoway_fe_iv`, `entropy_balance_weights`, `propensity_score_match` and `fit_heckman_selection` is compared with its
  reference, and each reference file names R, the package, their versions and the data's SHA-256.
- **AC2** (R1) Given an edited benchmark data file, when the tests run, then the hash check fails.
- **AC3** (R2) Deterministic quantities agree to `1e-6` relative. Where an optimiser or a ridge penalty prevents that, the
  test states the tolerance, the measured difference and the cause. No tolerance is chosen without a measured value.
- **AC4** (R2) Bootstrap p-values agree within a stated Monte Carlo margin, on a nested and on a crossed cluster design.
  A difference outside the margin is recorded as a finding and asserted as it is, not hidden by a wider margin.
- **AC5** (R2) For D1, D8 and D9, the test asserts the factor that links the two values.
- **AC6** (R3) Ratio averaging: the mean of ratios misses the true ratio and `ratio_of_sums` recovers it.
- **AC7** (R3) Look-ahead ownership: an undated snapshot assigns past emissions to the wrong parent and dated links in
  `EntityCrosswalk` do not.
- **AC8** (R3) Shared spend driver: `shared_input_lineage` raises its warning. The example says CausaTerra only warns.
- **AC9** (R4) The README table points each task to a function or analysis that exists, checked by a test.

## Design

```text
tests/benchmarks/
  make_data.py          synthetic inputs, fixed seed          -> data/*.csv
  generate_reference.R  run by a maintainer, never by CI      -> reference/*.json (values, versions, data hashes)
  test_parity.py        reads data and reference only
tests/test_pitfalls.py  three examples, also the README's source
```

R environment: a container image with a pinned R version and package snapshot, run by hand. `make_data.py` output is
committed, so the Python side never regenerates it in CI.

## Options Considered

| Decision | Option | Pros | Cons |
|---|---|---|---|
| Where R runs | **A. Container with pinned R (chosen)** | Versions reproducible; nothing installed on the machine | Image download; needs Docker running |
| | B. Install R locally | Simple to debug | Versions drift; another install to maintain |
| | C. Manual GitHub Actions job | Nothing local | Needs a push for every change |
| What CI compares | **A. Committed reference values (chosen)** | Offline and fast | Goes stale until regenerated |
| | B. Run R in CI | Always current | Slow; a CRAN change breaks the build |

## Failure Modes

| What breaks | Detected by | What happens |
|---|---|---|
| `fwildclusterboot` cannot be installed (archived from CRAN 2024-05-29; its r-universe page answered 403) | Slice 1 | Try the CRAN archive or the source repository; else use the Python `wildboottest` package and say the reference is not R |
| A package argument was renamed (`fixest` `ssc`) | Script fails | Fix the script; the version is recorded |
| A real disagreement | AC3, AC4 | Stop, record it, open a T2 item. Do not widen the tolerance |
| Data and reference drift apart | AC2 | Test fails |

## Rollout and Rollback

Tests and documentation only. Rollback is a revert.

## Open Questions

- Decided by the maintainer, 2026-12-16: spec and plan approved, with R run in a container.
- `[TO CONFIRM]` Maintainer: permission to download the R container image and packages, asked in slice 1 with name,
  source and size. Approving the container approach did not approve a download.
- `[ASSUMPTION]` `wildboottest` is an acceptable fallback reference. Not checked that it installs or supports this case.
- `[ASSUMPTION]` `rocker/r-ver` offers the needed pinning. Not checked.

R facts were checked on 2026-12-16 against the CRAN pages and manuals of `ebal` (0.2.1), `MatchIt`, `fixest` (`ssc`) and
`fwildclusterboot`. `sampleSelection` was not checked.
