# Engineering Charter

## 1. Mission and Scope

CausaTerra is a standalone research framework that fetches free and open-access sources, turns them into normalised tables,
assembles panels and runs estimators, for carbon accounting, climate, GreenOps and LCSA work.

Out of scope: any one study's data, configuration, cohort labels, hypotheses or results. A study keeps those in its own
folder and takes its slice through `causaterra-extract`.

## 2. Invariants (Read-Only Law)

- **INV1. Study-independent.** Nothing committed (code, comments, tests, docs, records, commit messages) names a study, a
  paper or a predecessor codebase. Comparisons against a study are recorded only in the ignored `notes/` folder.
- **INV2. History is kept.** Pushed commits on `main` are never rewritten. A mistake is corrected by a new commit.
- **INV3. No data or secrets in Git.** Fetched data stays in the data home. Keys are never committed, logged, written to
  saved files or put in error messages.
- **INV4. Licence is declared.** Every source states its licence and `redistribution`. `fetch_only` and `proprietary` values
  never enter a public deposit.
- **INV5. Refusals and terms are respected.** No source fetches from a site whose terms bar it, or works around a refusal,
  a bot check or `robots.txt`. A rate limit stops the run with progress saved.
- **INV6. No guessing.** Records are linked by identifiers or unique exact names, never by substring or fuzzy match. A value
  that is missing or in conflict stays missing.
- **INV7. Reported numbers are stable.** The golden tests hold at their tolerances. A commit that changes a reported number
  says which and by how much.
- **INV8. Claims match evidence.** Tests run offline; a source counts as run live only when `docs/DEVELOPMENT_RECORD.md`
  logs the run with its limits.

## 3. Architecture and Boundaries

| Module | Holds | May depend on |
|---|---|---|
| `causaterra.core` | specs, keys, licence, manifest, metrics | third-party only |
| `causaterra.warehouse` | sources, data home, entity spine | `core` |
| `causaterra.analyses`, `econometrics` | estimators | `core` |
| `causaterra.packs.*` | field-specific derivations and sources | `core`, `warehouse` |
| `causaterra.plugins` | adapters for local or licensed inputs | `core`, `warehouse` |
| `causaterra.reporting`, `cli` | reports and entry points | all of the above |

`[TO CONFIRM]` The dependency column states the intent; no tool checks it.

- Storage: Parquet and CSV in the data home, with SHA-256 recorded in its catalogue.
- External systems: the providers named by each source.
- Locked decisions: the local roadmap in `notes/` (not published).

## 4. Specialist Panel and Veto Conditions

| Lens | Jurisdiction | Veto condition |
|---|---|---|
| Architecture | module boundaries, study independence | "Study-specific names, data or behaviour enter the package." |
| Data and Licence | provenance, identifiers, units, redistribution | "A value can reach output with the wrong firm, unit, year or licence." |
| Test | offline tests, golden checks, failure paths | "A risky path has no test, or a golden tolerance is loosened without a stated reason." |
| API and Compatibility | CLI, `StudySpec`, table columns | "An existing config or table column changes meaning without notice." |
| Security and Privacy | keys, requests, parsing of downloaded files | "A credential can leak, or fetched content can run code or write outside the data home." |
| Domain | carbon accounting and econometrics | "A method is not what its name or documentation says it is." |

## 5. Non-Functional Budgets

- Python 3.11 or later; CI on Ubuntu and Windows with 3.11 and 3.12.
- Test suite run time: `[TO CONFIRM]` (about 40 to 60 seconds observed on the development machine).
- Memory, availability and recovery budgets: `[TO CONFIRM]`.
- Fetching: resumable; no retry after a refusal or rate limit.

## 6. Environments and Release Rules

- Local: `.venv` in the repository; `python -m pytest -q`. There is no staging or production service.
- Release: a GitHub release from a commit whose CI is green; Zenodo mints the DOI from it.
- Commit, push, merge and release happen only when the maintainer asks.
- Before any commit, run the gates in `gates.json`.

## 7. Known Failures and Debt

Baseline on 2026-12-16 (Windows, Python in `.venv`): `unit` passed (322 tests) and `independence` passed. No known gate
failures.

Debt: the `independence` gate needs `notes/forbidden_terms.txt`, so it runs only where that file exists (not in CI), and it
does not check commit messages. Older commit messages and `docs/DEVELOPMENT_HISTORY.csv` hold names that stay under INV2.
