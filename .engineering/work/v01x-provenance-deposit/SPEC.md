# Spec: v0.1.x portable provenance, deposit description and unit guard

Tier: **T2**. It changes a saved file format and a command-line contract (`run_manifest.json`, `<panel>.provenance.json`,
`causaterra-verify`), decides what personal information goes into files that users publish, reads files other people
wrote, and can stop an aggregation or an export that runs today.

Revised after [design review 1](reviews/design1.md) (`D1` to `D10` below), [design review 2](reviews/design2.md) (`D2`
again, and `D11` to `D15`) and [design review 3](reviews/design3.md) (`D2` again, and `D16`).

## Problem and Outcome

Current behaviour, from the code:

- `run_manifest.json` stores the config path and input paths as given (`src/causaterra/core/manifest.py:82`, `:91`), and the
  whole spec, including `panel_path`, `out_dir`, `config_path` and `extract` (`core/study.py:265`). Absolute paths carry
  the user's account name. `replication_report.md` prints them (`reporting/bundle.py:102-104`).
- `<panel>.provenance.json` stores the data home, the extract config and the study inputs, with paths as dictionary keys
  (`warehouse/extract.py:204-216`).
- `causaterra-verify` checks hashes only. It resolves recorded paths against the current directory
  (`core/manifest.py:167-185`), prints the hash it computed on a mismatch, and cannot re-run anything.
- An analysis `table` or `figure` parameter is used as a file name unchecked (`analyses/base.py:199-200`,
  `econometrics.py:753-755`), so an absolute or `../` value writes outside the output folder.
- Adapters read `data/raw` under the current directory and are skipped without an error when a file is missing
  (`plugins/base.py:17-19`, `plugins/overlay.py:37-38`). Their files are not recorded as inputs.
- The manifest records seven package versions (`core/manifest.py:105`), not the environment that was used, and no command.
- A public deposit has a hash manifest but no machine-readable description of its columns.
- `rollup_panel` adds values without looking at their unit or currency (`core/keys.py:358-405`), although sources return
  mixed currencies.

Outcome: outputs can be published without exposing local paths, another person can safely re-run them and see whether the
tables match, a deposit describes itself, and a declared unit mismatch stops the aggregation.

## Scope and Non-Goals

In scope: the `v0.1.x` rows of section 5.2 of the local roadmap.

Not in scope, each a separate work item:

- Parity tests against R tools and the pitfall examples (roadmap 5.1). R is not installed on the development machine.
- Comparison with, and retirement of, the earlier collection scripts.
- New sources, Tier B crawlers, `joint_tradeoff`, any web service.
- Converting currencies, price years or GWP vintages. The guard refuses them; it does not convert them.
- Re-running studies that use adapters, or whose panel was passed in memory. `--rerun` refuses both.
- Removing an absolute path outside the study folder, data home and home directory that a user typed into free text
  (a label, a column name).

## Requirements

- **R1** In files written by a run or an extract, no path field holds an absolute path, and no key or string anywhere holds
  the home directory, the data home or the study folder. The manifest records no environment variables.
- **R2** A run manifest records the command (when run from the command line) and the installed versions of CausaTerra's
  dependencies.
- **R3** `causaterra-verify --rerun` recomputes the tables from the recorded spec and panel and compares them with a
  stated tolerance, or says why it cannot.
- **R4** A public deposit includes a Frictionless data package descriptor.
- **R5** An aggregation over mixed units raises, where units are declared, for values, weights, numerators and
  denominators.
- **R6** Manifests written by `0.1.0` still load and verify, except that inputs recorded as network paths (on Windows, any
  path that starts with a separator) are refused. Reported numbers do not change.
- **R7** No spec or manifest can make CausaTerra write outside the folder it was given for output (a temporary folder
  during `--rerun`), and verifying someone else's manifest does not reveal file contents or hashes.

## Acceptance Criteria

- **AC1** (R1) Given a study, its outputs and a data home under temporary folders, when it is extracted with
  `--public-deposit` and run with `causaterra-run`, then a scan finds none of those folders or the home directory in any
  written file. The scan parses JSON and checks keys and values, reads Parquet as a table, and searches all other files
  as bytes, with both path separators, JSON-escaped forms and, on Windows, any letter case. A planted leak of each form
  makes the scan fail.
- **AC2** (R1) Given an input outside the study folder and the data home, when the manifest is written, then it is recorded
  as `<external>/<file name>` with its SHA-256, and `verify` warns "not checked" instead of passing it silently. Given
  `--panel` with that panel file, `verify` checks it; given a different file, it fails.
- **AC3** (R1, R3) Given a run started from the study's parent folder with a relative `--config` and `--panel`, when the
  study folder and outputs are copied elsewhere and `causaterra-verify` runs from a third directory, then config, panel
  and artifact hashes verify.
- **AC4** (R2) Given `causaterra-run`, written as `--opt value` or `--opt=value`, when the manifest is written, then it lists
  the command with portable paths and a name and version for every installed dependency of CausaTerra, and no unrelated
  package.
- **AC5** (R3) Given that copy, when `causaterra-verify --rerun` runs, then it exits 0 and reports the number of tables
  compared; the original outputs are unchanged. Given a study with its config in `config/` and `panel: ../data/panel.csv`,
  `--rerun` without `--panel` says the panel cannot be located, and with `--panel` exits 0.
- **AC6** (R3) Given one altered value in a recorded table, an altered panel, or a table missing from either side, when
  `--rerun` runs, then it exits non-zero and names the table or input.
- **AC7** (R3) Given a different installed version of a tracked package, when `--rerun` runs, then the report lists the
  difference as a warning.
- **AC8** (R4) Given a public deposit in CSV, when the Frictionless validator reads `<stem>_public.datapackage.json`, then
  it passes in CI, identifier columns are typed as strings, the unit and time keys are the primary key, and no redacted
  column appears. Given keys that are missing, empty or not unique, the descriptor has no primary key and the extract says
  why.
- **AC9** (R4) Given a value changed to the wrong type in the public CSV, when validated, then it fails.
- **AC10** (R5) Given units declared by `unit_cols` or a `<column>_unit` column, when one group holds two units, or a
  missing unit on a row that contributes, in a value, weight, numerator or denominator column, then `rollup_panel` raises
  `UnitError` naming the column, the units and the group. Given two firms in different currencies grouped by firm, it
  passes and the output carries the unit; rolling that output up across the two firms raises. The same holds for a ratio
  with a unit declared on one side only.
- **AC11** (R5) Given a mass or energy column with its `<column>_unit` column, when `convert_units` is applied, then
  `ktCO2e`, `tCO2e`, `kgCO2e`, `MWh`, `GJ`, `TJ` and `kWh` convert within one dimension to a relative tolerance of `1e-12`
  and the unit column shows the new unit. A missing unit column, a value with no unit, any other unit string, or a
  conversion across dimensions raises.
- **AC12** (R6) Given a manifest fixture written by `0.1.0`, when verified, then `ok`, the checked count and the files named
  in errors are as before. The golden tests pass unchanged.
- **AC13** (R7) Given a spec whose `table`, `figure` or `preset_options` name is absolute or holds a separator or `..`, when
  run or re-run, then it raises before writing that file, and a sentinel file at the target is unchanged.
- **AC14** (R7) Given a hostile manifest, when verified or re-run, then it fails and no computed hash appears in any
  output. Cases for schema `1.1`: a `study_root` that climbs too far; an input path that leaves the study folder and data
  home (by `..` or a link) or is absolute; a table or artifact name that is not a single file name, or a link that leaves
  the manifest's folder; `.env` or another dot file; a `study_root` whose name starts with `.`. For schema `1.0`: `.env`
  or another dot file as config or input, and a wrong expected hash for an ordinary file. For any schema: a missing or
  unknown `schema_version`, and a network path, refused before any filesystem call, including on Windows the `\??\UNC\`
  form with either separator.
- **AC15** (R3) Given a manifest that lists adapters, records an in-memory panel, has a schema other than `1.1`, or whose
  panel cannot be located and no `--panel` is given, when `--rerun` runs, then it exits non-zero before running anything
  and says which of these it is.
- **AC16** (R1) Given two study inputs outside both folders with the same file name, when extracted, then the provenance
  lists both with their own hashes.
- **AC17** (R1, R3) Given a run with `--out-dir` outside the study folder, when `causaterra-verify` runs, then it checks the
  tables and artifacts and passes, warning about inputs it cannot locate; with `--root` it checks those too.
- **AC18** (R3) Given an output folder that already holds a dot file, when a run is exported and verified, then the dot
  file is not recorded and `verify` passes.

## Design

| Part | Module | Contract |
|---|---|---|
| Plain names | `core/portable.py` (new) | `plain_name(name)`: non-empty, no `/`, `\` or `:`, no leading `.`. Called where names become files: `write_table` and `plot_event_study`, so every spec key is covered. |
| Data home lookup | `core/home.py` (new) | `default_home` moves here; `warehouse.home` imports it, so `core` needs nothing from `warehouse`. |
| Path portability | `core/portable.py` | See "Paths" below. |
| Manifest | `core/manifest.py` | Schema `1.1`. Paths are resolved to absolute in memory and made portable on `save()`. New fields: `study_root`, `command`, `environment`. `record_artifacts` skips names starting with `.` (`D14`). |
| Provenance | `warehouse/extract.py` | `schema_version` `1.1`; `study_inputs` becomes a list of `{path, sha256, size_bytes}` (`D4`). Nothing in the package reads the old mapping (`core/study.py` reads `data_sources` and `column_origins` only). |
| Verify | `core/manifest.py`, `cli.py` | See "Verify and re-run". Options `--root DIR`, `--home DIR`, `--panel FILE`. |
| Re-run | `core/rerun.py` (new) | See "Verify and re-run". |
| Data package | `core/datapackage.py` (new), called from `warehouse/extract.py` | See "Data package". |
| Units | `core/units.py` (new), `core/keys.py` | See "Units". |

### Paths (D3, D4, D10)

**Study folder:** the folder of the config file; with no config, the folder of the panel file; with neither, none.

**Path fields** are the only values rewritten by meaning. Labels and column names are not.

| Field | Relative values are based on |
|---|---|
| manifest `config_path`, `input_files[].path`; `--config`, `--panel`, `--out-dir` in `command` | the current directory at run time, then resolved |
| `spec.config_path` | the current directory at run time, then resolved |
| `spec.panel_path`, `spec.out_dir`, every string in `spec.extract`; provenance `config` | left as written, unless it has a `..` segment: then resolved against the study folder |
| provenance `data_home`, `study_inputs[].path` | already resolved |

An absolute or resolved value becomes, using the most specific folder that contains it: a relative POSIX path (study
folder), `$CAUSATERRA_HOME/<rel>` (data home), else `<external>/<file name>`.

**Final sweep:** before any JSON is written, every key and string is searched for the study folder, data home and home
directory, and each occurrence at a path boundary is replaced by `<study>`, `$CAUSATERRA_HOME` or `<home>`. A folder that
is a drive or filesystem root is not searched for. This covers fields added later and paths inside longer strings.

**Command:** stored as a list rebuilt from the parsed options, not from `argv`: `causaterra-run`, then each option and
its value as two items.

`study_root` records the study folder relative to the manifest's folder, only in these forms: `.`, `..`, `../..`, or up
to two `..` followed by one name, or one name. Anything else is `null`. A name that starts with `.` is also treated as
`null` when the manifest is read, so a manifest cannot make a dot folder the study folder (`D16`); `--root` still can. A
recorded value that is not an allowed form is used as none and, unless `--root` is given, fails `verify` (AC14); a run
never writes one.

### Verify and re-run (D2, D5, D9, D11, D12)

**All schemas.**

- `schema_version` is read from the file itself, not from a dataclass default. Anything but `1.0` or `1.1`, or none, fails
  `verify` and `--rerun`.
- No message prints a computed hash; it says the file differs.
- Every recorded path and name is checked by its text before any filesystem call. A network or device path is refused,
  because on Windows even testing it contacts the server. On Windows that is any recorded path starting with a separator,
  of either kind: UNC, `\\?\`, `\??\` (which starts with only one) and rooted paths with no drive letter (`D2`).
  Elsewhere it is a path starting with two separators.

**Tables and artifacts** are read from the manifest's own folder, wherever that is. Each name must be a single file name
(no separator or `:`, not `.` or `..`), and a link that leaves the folder is refused. `.env` is refused in both schemas,
and any other name starting with `.` in `1.1`; `1.0` recorded such files, so they are still checked there.

**Config and inputs, schema `1.1`.** A recorded path must be relative, `$CAUSATERRA_HOME/<relative>` or
`<external>/<name>`; absolute, rooted and drive-relative paths are refused. The roots come from the verifier: the study
folder is `--root`, else the recorded `study_root` if it has an allowed form, else none (relative inputs are then "not
checked"). The data home is `--home`, else the verifier's own. A file is read only if its resolved path, links followed,
is inside one of those two folders and no part below that folder starts with `.`.

**Config and inputs, schema `1.0`.** The old resolution is kept, absolute paths (on Windows, those with a drive letter)
included, so `0.1.0` manifests verify as before. The two changes are the network-path refusal above and the refusal of a
file whose resolved name starts with `.`.
`--skip-inputs` still checks the outputs of a study that ran from a network share.

**`--panel FILE`** names the panel when the recorded location cannot be used (outside the study folder and data home,
moved, or no study folder). It is used in place of `input_files[0]` and accepted only when its SHA-256 equals the recorded
one. The verifier chose the file, so the root rules do not apply to it.

A recorded input that lies inside a known folder but is missing is an error, as it is today; "not checked" is only for an
input that cannot be located.

A manifest with adapters gets a `verify` warning: adapter inputs are not recorded.

`--rerun`, in order:

1. Refuse: a schema other than `1.1`; adapters in the spec; panel `<in-memory-panel>`; without `--panel`, a panel that is
   `<external>/...` or not found.
2. Rebuild `StudySpec` from `manifest.spec` (round trip checked on three configs, 2026-12-16), then clear its
   `config_path`, `panel_path`, `out_dir` and `extract`. `Study.run` would otherwise test and hash `spec.config_path`
   (`core/manifest.py:81-83`), a path the sender chose.
3. Hash the file named by `--panel`, else `input_files[0]`, the panel actually used (not `spec.panel_path`, which the
   run's `--panel` may have overridden).
4. Run into a temporary folder.
5. Compare the set of tables, then each by column: exact for text, tolerance for numbers.
6. List package version differences as warnings.

Tolerances follow the golden tests: a tight default, `1e-5` when the analysis the re-run used is iterative (`heckman`, under
whatever table name; a recorded `analysis` that differs from it fails), and the same list of noise-derived columns, moved into the package so both use one definition.

### Data package (D8)

- Written only with a public deposit, as `<stem>_public.datapackage.json` beside the public panel, so a second extract
  with another output name does not overwrite it.
- Primary key: unit and time columns, only when both are kept, non-empty and unique; otherwise none, with a printed reason.
  Each key field also has `constraints: {required: true}`, without which a missing key passes validation.
- A timezone-naive datetime column whose values are all midnight is typed `date`, because CSV writes it that way; any
  other datetime column is `datetime`.
- `sources`: one entry per consumed source with its attribution line. No package-wide `licenses` entry, because columns
  carry different licences.
- The descriptor gives the panel's own format (CSV or Parquet).

### Units (D6, D13, D15)

- `RollupRule.unit_cols: dict[str, str]` maps a value, weight, numerator or denominator column to its unit column. Without
  an entry, `<column>_unit` is used when it exists. A key that is not one of the rule's columns raises.
- Within a group, the rows that contribute must carry one unit per column, compared as exact strings after trimming.
  Different columns may differ (revenue weights in EUR, values in tCO2e).
- The output has `<out_col>_unit` when a unit is declared for the value of a sum or weighted mean, or for either side of a
  ratio: the value's unit, or `numerator/denominator`, with `?` for a side with none declared (`EUR/?`). So groups may
  differ from each other without the unit being lost, and a later roll-up across them raises.
- Nothing declared: behaviour and columns are as today.
- `convert_units(df, column, to)` returns a copy. It reads each row's unit from `<column>_unit`, converts the value and
  writes `to` in that column for every row with a value; rows without one are left as they are. It takes no other unit
  column, so it cannot relabel one that several columns share. Factors: 1 ktCO2e = 1000 tCO2e = 1,000,000 kgCO2e;
  1 TJ = 1000 GJ; 1 MWh = 1000 kWh = 3.6 GJ. A missing unit column, a value with no unit, an unlisted unit or another
  dimension raises `UnitError`.

## Options Considered

| Decision | Option | Pros | Cons |
|---|---|---|---|
| Local paths | **A. Make the one manifest portable (chosen)** | Nothing private can be uploaded by mistake; one file | A file outside the study folder can no longer be re-checked from the manifest alone |
| | B. Keep full paths, add a `.public.json` copy | Local verification unchanged | Two files; users upload the output folder and the private one goes with it |
| What is rewritten | **A. Listed path fields, then a sweep for local folders (chosen)** | Labels are never changed; new fields and embedded paths are still covered | An unrelated absolute path typed into free text stays |
| | B. Rewrite every string that looks absolute | No list to keep | Changes labels starting with `/`; misses paths inside longer strings |
| Panel outside the study folder | **A. `verify --panel FILE`, matched by hash (chosen)** | Reads only what the verifier names; folder layout does not matter | One more option to type |
| | B. Study folder is the common parent of config and panel | No new option | Widens what `verify` may read; depends on where files happen to sit |
| `1.0` manifests | **A. Old resolution, no printed hashes, no network paths (chosen)** | `0.1.0` outputs still verify | Whoever runs `verify` still learns pass or fail for a file the sender named |
| | B. Hold them to the new roots | One set of rules | Breaks `0.1.0` manifests with inputs elsewhere |
| Adapter studies | **A. `--rerun` refuses them (chosen)** | Small; the limit is stated | Those studies cannot be re-run |
| | B. Record and hash every adapter file | Re-run covers them | New adapter contract; remote adapters have no file to hash |
| Lock | **A. Versions of the dependency closure (chosen)** | No new tool; no unrelated package names | Not installable as a lock file; no wheel hashes |
| | B. Require `uv.lock` or `pip-tools` | Reinstallable | A study folder is not necessarily a uv project; new tool |
| Units | **A. Declared unit columns, checked per group (chosen)** | No false alarms; calls without units unchanged | A mismatch with no declared unit still passes |
| | B. Every rule must declare a unit | Nothing is silent | Breaks every existing caller, including dimensionless columns |

Path decision: `.engineering/adr/0001-portable-paths-in-provenance.md`.

## Failure Modes

| What breaks | Detected by | What happens |
|---|---|---|
| A new field carries a local path | Final sweep; AC1 scans every file | Replaced; the scan fails if the sweep misses it |
| Panel moved or edited before re-run | Input hash before any computation | Error names the input; nothing is run |
| Recorded spec has keys this version does not know | `StudySpec.from_dict` raises | Error says which version wrote the manifest |
| Recorded analysis or metric is not installed | Registry lookup | Error names it |
| Study uses adapters | `spec.adapters` not empty | `--rerun` refuses before running |
| Different platform or library gives different floats | Tolerance comparison | Fails with table, column and largest difference; environment differences listed |
| Re-run interrupted | Temporary folder | Original outputs untouched |
| `study_root` not recordable (output folder far from the study) | `null` | Outputs are still checked; inputs "not checked" until `--root` is given |
| Panel outside the study folder and data home | Recorded as `<external>/...` | "Not checked", and `--rerun` refuses, until `--panel` is given |
| Validator not installed | It is a dev dependency only | Users are unaffected; CI installs it |

## Security and Data

- **Trust boundary:** `verify` and `--rerun` take a manifest that may come from someone else. The spec is parsed by
  `StudySpec`; analyses are looked up by registered name; adapters are refused; the recorded command is shown, never
  executed. Installed third-party analyses run their own code and are trusted as installed software.
- **Writing:** `--rerun` executes the recorded spec, so spec values reach file names. `plain_name` at the writers keeps
  every write inside the folder given (`D1`).
- **Reading:** computed hashes are never printed, network paths are refused by text and, for `1.1`, the roots are the
  verifier's (`D2`). Remaining: a `1.0` manifest can name any local file that is not a dot file, and a `1.1` manifest
  placed two folders below a sensitive folder can name a file there; `verify` compares it with a hash the sender chose,
  and only the person running it sees pass or fail.
- **Resource use:** a hostile spec can ask for a very large `reps` and make `--rerun` slow. Accepted; the user can stop it.
- **Leaks:** AC1 covers paths and account name. No manifest code reads credentials or records environment variables.
  Panel values are already governed by `split_public_deposit`.

## Rollout and Rollback

Ship as `0.1.1` when the maintainer asks. No data migration: old manifests are read, never rewritten. Release notes state
what is newly refused (a `table` or `figure` name with a path in it; mixed units where `<column>_unit` columns exist; a
manifest with a network path, on Windows a path with no drive letter that starts with a separator, a dot file or no known
`schema_version`) and that `verify` no longer prints computed hashes. From [code review 1](reviews/code1.md): a
recorded `study_root` that is a link, a malformed manifest, a manifest with no table or artifact and a re-run that
compares no table fail; a config with no recorded hash is reported as not checked; and on pandas 2, a roll-up over
categorical keys lists only the combinations that occur.
Rollback is a revert; manifests written as `1.1` still load in `0.1.0` (unknown keys are ignored, `core/manifest.py:149`),
but `0.1.0` cannot resolve their relative paths from another directory.

## Open Questions

- Decided by the maintainer, 2026-12-16: the unit guard applies only where units are declared.
- Decided by the maintainer, 2026-12-16: foreign keys are left out of the descriptor, because the entity tables are not
  part of a deposit. This differs from the roadmap.
- Decided by the maintainer, 2026-12-16: a panel that cannot be located is given with `verify --panel` and accepted on a
  matching hash.
- Decided by the maintainer, 2026-12-16: `0.1.0` manifests keep their input resolution, with no hash ever printed and
  network paths refused.
- `[ASSUMPTION]` `--rerun` refusing adapter studies is acceptable for `0.1.1` (recommended to the maintainer, who asked to
  proceed).
- `[ASSUMPTION]` "Joint outcomes raise on mismatched units" waits for `joint_tradeoff` in `v0.2.0`; no joint test exists.
- Checked in slice 1 ([spike](spike-frictionless.md)): `frictionless` 5.21.0 validates a primary key, CSV and Parquet
  resources, and accepts a version 2 descriptor. Whether it applies the whole version 2 profile was not checked.
