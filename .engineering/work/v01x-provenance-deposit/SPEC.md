# Spec: v0.1.x portable provenance, deposit description and unit guard

Tier: **T2**. It changes a saved file format and a command-line contract (`run_manifest.json`, `<panel>.provenance.json`,
`causaterra-verify`), decides what personal information goes into files that users publish, and can stop an aggregation that
runs today.

## Problem and Outcome

Current behaviour, from the code:

- `run_manifest.json` stores the config path and input paths as given (`src/causaterra/core/manifest.py:82`, `:91`), and the
  whole spec, including `panel_path`, `out_dir`, `config_path` and `extract` (`core/study.py:265`). Absolute paths carry
  the user's account name. `replication_report.md` prints them (`reporting/bundle.py:102-104`).
- `<panel>.provenance.json` stores the data home, the study input paths and the extract config
  (`warehouse/extract.py:204-216`).
- `causaterra-verify` checks hashes only. It resolves recorded paths against the current directory
  (`core/manifest.py:167-185`) and cannot re-run anything.
- The manifest records seven package versions (`core/manifest.py:105`), not the environment that was used, and no command.
- A public deposit has a hash manifest but no machine-readable description of its columns.
- `rollup_panel` adds values without looking at their unit or currency (`core/keys.py:316`), although sources return
  mixed currencies.

Outcome: outputs can be published without exposing local paths, another person can re-run them and see whether the tables
match, a deposit describes itself, and a declared unit mismatch stops the aggregation.

## Scope and Non-Goals

In scope: the `v0.1.x` rows of section 5.2 of the local roadmap.

Not in scope, each a separate work item:

- Parity tests against R tools and the pitfall examples (roadmap 5.1). R is not installed on the development machine.
- Comparison with, and retirement of, the earlier collection scripts.
- New sources, Tier B crawlers, `joint_tradeoff`.
- Converting currencies, price years or GWP vintages. The guard refuses them; it does not convert them.

## Requirements

- **R1** No file written by a run or an extract contains an absolute path, the user's home directory or a credential.
- **R2** A run manifest records the command (when run from the command line) and the installed versions of CausaTerra's
  dependencies.
- **R3** `causaterra-verify --rerun` recomputes the tables from the recorded spec and panel and compares them with a
  stated tolerance.
- **R4** A public deposit includes a Frictionless `datapackage.json`.
- **R5** An aggregation over mixed units raises, where units are declared.
- **R6** Manifests written by `0.1.0` still load and verify. Reported numbers do not change.

## Acceptance Criteria

- **AC1** (R1) Given a study under a temporary folder, with a canary key in the data home's `.env` and in the environment,
  when it is extracted with `--public-deposit` and run, then no written file contains the temporary root, the home
  directory, the data home path or the canary.
- **AC2** (R1) Given an input outside the study folder and the data home, when the manifest is written, then it is recorded
  as `<external>/<file name>` with its SHA-256, and `verify` warns "not checked" instead of passing it silently.
- **AC3** (R1, R3) Given a study folder and its outputs copied to another location, when `causaterra-verify` runs from a
  different current directory, then hashes verify.
- **AC4** (R2) Given `causaterra-run`, when the manifest is written, then it lists the command with portable paths and a
  name and version for every installed dependency of CausaTerra, and no unrelated package.
- **AC5** (R3) Given that copy, when `causaterra-verify --rerun` runs, then it exits 0 and reports the number of tables
  compared; the original outputs are unchanged.
- **AC6** (R3) Given one altered value in a recorded table, or an altered panel, when `--rerun` runs, then it exits
  non-zero and names the table or input.
- **AC7** (R3) Given a different installed version of a tracked package, when `--rerun` runs, then the report lists the
  difference as a warning.
- **AC8** (R4) Given a public deposit in CSV, when the Frictionless validator reads `datapackage.json`, then it passes in
  CI, identifier columns are typed as strings, the unit and time keys are the primary key, and no redacted column appears.
- **AC9** (R4) Given a value changed to the wrong type in the public CSV, when validated, then it fails.
- **AC10** (R5) Given a `RollupRule` naming a unit column (or a `<value_col>_unit` column beside the value) with two
  different values, or a missing value on a row that has a number, when `rollup_panel` runs, then it raises `UnitError`
  naming the column and the units.
- **AC11** (R5) Given a mass or energy column, when `convert_units` is applied, then `ktCO2e`, `tCO2e`, `kgCO2e`, `MWh`,
  `GJ`, `TJ` and `kWh` convert exactly within one dimension, and a conversion across dimensions, currencies, price years
  or GWP vintages raises.
- **AC12** (R6) Given a manifest fixture written by `0.1.0`, when verified, then the result is as before. The golden tests
  pass unchanged.

## Design

| Part | Module | Contract |
|---|---|---|
| Path portability | `core/portable.py` (new) | `portable(value, roots)` walks dicts, lists and strings. Inside the study folder: relative POSIX path. Inside the data home: `$CAUSATERRA_HOME/<rel>`. Any other absolute path: `<external>/<name>`. |
| Manifest | `core/manifest.py` | Schema `1.1`. Paths stay absolute in memory and are made portable on `save()`. New fields: `study_root` (study folder relative to the output folder, only when one contains the other or they share a parent; else `null`), `command`, `environment`. |
| Verify | `core/manifest.py`, `cli.py` | Resolve against `study_root`; `--root DIR` when it is `null`. `1.0` manifests keep the old resolution. |
| Re-run | `core/rerun.py` (new) | Rebuild `StudySpec` from `manifest.spec` (round trip checked on three configs, 2026-12-16), hash the panel first, run into a temporary folder, compare tables by column: exact for text, tolerance for numbers. |
| Data package | `core/datapackage.py` (new), called from `warehouse/extract.py` | Written only with a public deposit, describing the public panel. |
| Units | `core/units.py` (new), `core/keys.py` | `UnitError`, `convert_units`, `RollupRule.unit_cols`. |

Tolerances for `--rerun` follow the golden tests: a tight default and `1e-5` for the iterative (probit) tables, with the
same list of noise-derived columns, moved into the package so both use one definition.

## Options Considered

| Decision | Option | Pros | Cons |
|---|---|---|---|
| Local paths | **A. Make the one manifest portable (chosen)** | Nothing private can be uploaded by mistake; one file | A file outside the study folder can no longer be re-checked from the manifest alone |
| | B. Keep full paths, add a `.public.json` copy | Local verification unchanged | Two files; users upload the output folder and the private one goes with it |
| Lock | **A. Versions of the dependency closure (chosen)** | No new tool; no unrelated package names | Not installable as a lock file; no wheel hashes |
| | B. Require `uv.lock` or `pip-tools` | Reinstallable | A study folder is not necessarily a uv project; new tool |
| Units | **A. Declared unit columns (chosen)** | No false alarms; existing calls unchanged | A mismatch with no declared unit still passes |
| | B. Every rule must declare a unit | Nothing is silent | Breaks every existing caller, including columns that are dimensionless |

Path decision: `.engineering/adr/0001-portable-paths-in-provenance.md`.

## Failure Modes

| What breaks | Detected by | What happens |
|---|---|---|
| A new field carries a path and bypasses `portable` | AC1 scans every output file | Test fails |
| Panel moved or edited before re-run | Input hash before any computation | Error names the input; nothing is run |
| Recorded spec has keys this version does not know | `StudySpec.from_dict` raises | Error says which version wrote the manifest |
| Different platform or library gives different floats | Tolerance comparison | Fails with table, column and largest difference; environment differences listed |
| Adapter study reads `data/raw` from the current directory | Re-run cannot find the input | Error names the adapter; documented limit |
| Re-run interrupted | Temporary folder | Original outputs untouched |
| Validator not installed | It is a dev dependency only | Users are unaffected; CI installs it |

## Security and Data

- **Trust boundary:** `--rerun` takes a manifest that may come from someone else. It is data only: the spec is parsed by
  `StudySpec`, analyses and adapters are looked up by registered name, and nothing is imported or executed from a path in
  the file. The recorded command is shown, never executed.
- **Abuse: a manifest points outside its folder** (`../../`). Re-run and verify only read files and hash them. A path that
  resolves outside `study_root` and the data home is refused.
- **Abuse: table names with path parts** (`../x`). Table and artifact names must be plain file names.
- **Leaks:** AC1 covers paths, account name and keys. Panel values are already governed by `split_public_deposit`.
  Spec values a user typed (labels, column names) are kept as written.

## Rollout and Rollback

Ship as `0.1.1` when the maintainer asks. No data migration: old manifests are read, never rewritten. Rollback is a
revert; manifests written as `1.1` still load in `0.1.0` (unknown keys are ignored, `core/manifest.py:149`), but
`0.1.0` cannot resolve their relative paths from another directory.

## Open Questions

- Decided by the maintainer, 2026-12-16: the unit guard applies only where units are declared (option A above).
- Decided by the maintainer, 2026-12-16: foreign keys are left out of `datapackage.json`, because the entity tables are
  not part of a deposit. This differs from the roadmap.
- `[ASSUMPTION]` "Joint outcomes raise on mismatched units" waits for `joint_tradeoff` in `v0.2.0`; no joint test exists.
- `[ASSUMPTION]` Data Package version 2 and the `frictionless` library validate it. Checked in slice 1 before any code
  depends on it (not verified from documentation yet).
