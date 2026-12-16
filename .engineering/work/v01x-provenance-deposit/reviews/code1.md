# Code review 1 and red team: v0.1.x portable provenance, re-run, deposit description, unit guard

2026-12-16. Independent session (did not design or write the work). Reviewed at `60027a1`; commits `415f3f9`,
`02933e4`, `918d301`, `9ffd0b9`, `fbff9b9`, `be4ab0a`, `e7d074f`. No product code was changed.

## Verdict: Revise

No Blocker. 2 Major, 9 Minor. The path, name and hash rules held against the hostile cases tried. The Major that
matters is in the unit guard: on a supported pandas version it can put one currency's label on another row's value.

| Severity | Count | IDs |
|---|---|---|
| Blocker | 0 | |
| Major | 2 | R1, R2 |
| Minor | 9 | R3 to R11 |

## Evidence checked at head

| Check | Result |
|---|---|
| `python -m pytest -q` (Windows 11, Python 3.12.16, pandas 3.1.2) | 510 passed, 1 skipped |
| `independence` gate (`git grep` with `notes/forbidden_terms.txt`) | no match |
| GitHub CI on `60027a1` | success |
| `run_gates.py --check evidence.json --tier T2` | **STALE** (R2) |

## Fixes applied, 2026-12-16 (by the reviewing session, so not verified)

All 11 rows are marked Fixed, not Verified. The verdict above is for `60027a1`; the changes are uncommitted and need a
fresh look. 26 regression tests were added; 25 failed before the fixes and the `1.1` device case already held. Gates
at T2 passed after them (`evidence.json`), with 537 tests passed and 1 skipped. The attack script was re-run: no
traceback or hang. `d_md_tex_report_altered` still passes by design (R7: the output and the README now say only CSV
tables are compared), and `e_forged_line` passes with the sender's text shown escaped. R1 is still only simulated on
pandas 2.

## Action matrix

| ID | Severity | Lens | Finding | Where | Fix direction | Status |
|---|---|---|---|---|---|---|
| R1 | Major | Data | Unit labels land on the wrong rows with categorical group columns under `observed=False` | `core/keys.py:355`, `:407`, `:425`, `:472-479` | Pass `observed=True` to every `groupby` in `rollup_panel` and `_group_units`, or require `pandas>=3`. Add a test with two categorical group columns | Fixed |
| R2 | Major | Test | `evidence.json` was recorded at `c54cb96`, before the units code was committed | `evidence.json` | Re-run `run_gates.py` on the final commit, after the fixes | Fixed |
| R3 | Minor | Security | A `study_root` that is a link moves the read root anywhere, including a dot folder | `core/manifest.py:346-348` | Refuse a recorded `study_root` whose resolved path differs from the unresolved one (a link), unless `--root` is given | Fixed |
| R4 | Minor | Security | A `1.0` manifest naming `CON` or `CONIN$` makes `verify` wait on the console | `core/manifest.py:416`, `:448` | Read only `path.is_file()` | Fixed |
| R5 | Minor | Reliability | A malformed manifest, or an unreadable recorded CSV, ends in a traceback | `core/manifest.py:271-274`, `:439-440`, `:480`; `core/rerun.py:68`, `:149`, `:162` | Check the shape at load; report a failed verification; catch read errors around `_read` | Fixed |
| R6 | Minor | Security | The manifest chooses the tolerance its own tables are compared with | `core/rerun.py:149`, `:162` | Take `analysis` from the re-run's `manifest.tables`; report a difference from the recorded one | Fixed |
| R7 | Minor | Domain | `--rerun` compares CSV tables only; the README does not say so | `core/rerun.py:152-163`, `README.md:281` | State it in the README and in the PASSED line, or compare the other formats too | Fixed |
| R8 | Minor | Reliability | `verify` prints PASSED when it checked nothing, or skipped a hash without saying | `core/manifest.py:420`, `cli.py:115` | Fail or warn on: no `config_sha256` with a `config_path`; no tables and no artifacts; 0 tables compared | Fixed |
| R9 | Minor | Security | Manifest text is printed raw, so it can forge a PASSED line and hide later lines | `core/manifest.py:414`, `:446`; `cli.py:109-112` | Strip control characters and newlines from every printed message | Fixed |
| R10 | Minor | Data | A Parquet deposit with a timedelta column gets a descriptor that fails validation | `core/datapackage.py:25-48` | Declare `duration` for timedelta in Parquet | Fixed |
| R11 | Minor | Security | README says `verify` refuses dot files; R3 gets one read through a link | `README.md:280` | Closes with R3 | Fixed |

## Findings

Repro scripts: [code1_attack.py](code1_attack.py) (hostile manifests and specs, groups A to F) and
[code1_probes.py](code1_probes.py) (units and data package). Run from any folder with the repository's venv; the
argument is an empty work folder, which holds everything they create.

```powershell
.venv\Scripts\python.exe .engineering\work\v01x-provenance-deposit\reviews\code1_attack.py $env:TEMP\ct-attack
```

```powershell
.venv\Scripts\python.exe .engineering\work\v01x-provenance-deposit\reviews\code1_probes.py $env:TEMP\ct-probes
```

### R1 (Major): wrong unit on a value

`pyproject.toml` allows `pandas>=2.2`, where `groupby` defaults to `observed=False` for categorical keys. The result
frame then holds every combination of the categories, but `_group_units` numbers the groups with `ngroup()` and the
labels are placed by position (`reindex(range(len(result)))`).

Input, with `firm` and `year` categorical, rolled up by both:

| firm | year | v | v_unit |
|---|---|---|---|
| a | 2021 | 1.0 | EUR |
| b | 2020 | 4.0 | USD |

Output:

| firm | year | total | total_unit |
|---|---|---|---|
| a | 2020 | missing | EUR |
| a | 2021 | 1.0 | **USD** |
| b | 2020 | 4.0 | missing |
| b | 2021 | missing | missing |

The EUR value is labelled USD, which is what the guard exists to prevent (charter Data veto). Parquet panels keep
categorical columns, so this needs no unusual call.

**Limit of the proof:** reproduced on pandas 3.1.2 with `observed=False` forced on `DataFrame.groupby`. No pandas 2
is installed on this machine and none was downloaded, so it has not been run on 2.x itself. CI installs the newest
pandas only, so CI does not cover it either. `observed=True` also drops the empty combination rows that 2.x returns
today, which is a change for 2.x users and belongs in the release notes.

### R2 (Major): stale gate evidence

The skill's rule makes stale evidence a Major at code review. Both gates were run by hand at head and passed (table
above), so this closes with one `run_gates.py` run after the fixes.

### R3 and R11 (Minor): `study_root` through a link

Put a link named `data` in the output folder, pointing at another folder (the case used a dot folder), then set
`"study_root": "data"` and an input `credentials` with its SHA-256. Observed: exit 0, `PASSED`, and the file was
read. `_find_portable` looks for dot parts only below `study_dir`, which is already the link's target. A literal
`"study_root": ".private"` is refused, and a link *below* the study folder that leaves it is refused.

Impact: the sender's bundle must carry the link (tar and git keep symlinks on Linux and macOS; on Windows the test
used a junction, which a zip does not carry). Only the person running `verify` sees pass or fail, and no content or
hash is printed. It does break the guarantee stated for D16 and the link clause of AC14.

### R4 (Minor): `verify` hangs on a console device

A `1.0` manifest with an input path `CON` or `CONIN$`: `verify` printed nothing and was killed after 60 s. Windows
`Path("CON").exists()` is true and `is_file()` is false. The dot-file check passes it, and `sha256_file` then reads
the console. The `1.1` cases did not hang. By reading only, a `1.0` input `/dev/zero` on Linux would not end either
(not run); `is_file()` covers both.

### R5 (Minor): tracebacks

All exit 1, so none passes falsely.

| Manifest or file | Exception |
|---|---|
| not JSON; `[1]`; `null` | `JSONDecodeError`; `AttributeError` |
| 100,000 nested arrays | `RecursionError` |
| `input_files` `"abc"` or `[1]`; `tables` `[1]` or `null`; `artifacts` `["x"]` | `AttributeError`, `TypeError` |
| `spec` `"x"` or `null`; `environment` `[1]` with `--rerun` | `AttributeError`, `TypeError` |
| recorded CSV not UTF-8, or with ragged rows, with `--rerun` | `UnicodeDecodeError`, `ParserError` |

### R6 (Minor): tolerance chosen by the sender

Multiply `coef` in a recorded table by `1 + 5e-6` and rehash the artifact: `--rerun` fails, as it should. Then also
set every `tables[].analysis` to `"heckman"`: `PASSED`. The difference that can be hidden is bounded by 1e-5
relative, which is why this is Minor.

### R7 (Minor): what `--rerun` does not compare

Edit the numbers in the `.md`, `.tex` and report files and rehash them in the manifest: `--rerun` prints "all hashes
and expected outputs verified". Figures are not compared either. A reader of `replication_report.md` can read the
PASSED line as covering it.

### R8 (Minor): PASSED with nothing, or less than it says, checked

- `{"schema_version": "1.1"}`: `verify` prints "PASSED: all hashes and expected outputs verified" after 0 files.
- Change the config and set `config_sha256` to `null`: `PASSED`, and the config is counted as checked.
- A spec whose analyses produce no table, with `tables` and `artifacts` emptied: `--rerun` compares 0 tables and
  prints `PASSED`.

### R9 (Minor): terminal text from the manifest

An input path `<external>/x\n[Verify] PASSED: all hashes and expected outputs verified.\x1b[8m` prints a PASSED line
of the sender's wording and switches on concealed text before any later `[ERROR]` line. The exit code stays correct,
so scripts are not misled.

### R10 (Minor): timedelta in a Parquet deposit

Declared `string`; Frictionless reports `type-error`. CSV passes. No current source is known to produce such a
column (not checked).

## Red team record

Rules of engagement, from the task brief: the maintainer's own code; this repository run locally; temporary folders
only; no network target (the UNC strings name `127.0.0.1` and were refused by their text); no load testing.

### Held

| Attack | Result |
|---|---|
| Input paths, `1.1`: `..`, absolute, drive-relative, UNC with either slash, `\??\UNC\`, `$CAUSATERRA_HOME` climbing or absolute, `<external>/../..` | refused or "not checked" |
| `.env` as input or output name, with `::$DATA`, trailing dot or space, other letter case, both schemas | refused |
| Output names `..`, `../x`, with `:`, with NUL byte, `CON`, `CONIN$`, `NUL` | refused, missing or mismatch |
| 5,000-character names, 40,000-character path | failed cleanly |
| A link below the study folder that leaves it; literal dot `study_root` | refused |
| Spec `table` or `figure` absolute, climbing or with `:`, under `--rerun` | raised before writing; sentinels unchanged |
| Spec `config_path`, `panel`, `out_dir`, `outputs`, `extract` naming other places | ignored; nothing written there |
| Adapters as string or blank list; unknown spec key | refused |
| Computed hash or file content in any output | none seen |
| Code execution from the spec | no `eval`, `exec`, `pickle` or dynamic import of spec text found; analyses are looked up by name; the recorded command is not run |

### Protected strengths

| ID | Strength |
|---|---|
| S1 | Recorded paths are judged by their text before any filesystem call |
| S2 | No computed hash is ever printed |
| S3 | `plain_name` sits at the two writers, so every spec route to a file name is covered |
| S4 | `--rerun` drops the sender's `config_path`, `panel_path`, `out_dir` and `extract`, and checks the panel hash before running |
| S5 | A wrong-typed path field is refused, not used |

## Decisions for the author

- R1: pass `observed=True` (keeps `pandas>=2.2`) or require `pandas>=3`. Either way, a CI job on the oldest allowed
  pandas would have caught this.
- R7: saying what is compared is the small fix; comparing `.md` and `.tex` adds code for little gain.

## Not checked

- Linux and macOS behaviour; everything ran on Windows 11 with Python 3.12 (CI covers the test suite on Ubuntu).
- pandas 2.x and numpy 1.x themselves (R1 is simulated).
- File symlinks (they need a privilege on this machine) and links that point to a network share.
- Network traffic was not monitored; "no server contacted" rests on the refusal messages and the code.
- Resource exhaustion: huge `reps`, huge files, very wide panels.
- AC1 to AC18 were not mapped one by one to tests; the definition of done still needs that demonstration.
- Leak forms beyond the existing scan (8.3 short names, `file://` addresses, WSL-style paths).
- Sources, fetching and adapters (outside this work item); installed third-party analyses.
- A dependency audit; the full Frictionless version 2 profile; a second-model review.
- A code path for `preset_options` naming a file: none was found in the presets by reading; not exercised.

This does not replace an independent penetration test where one is required.

## Next step

`build-engineer`: fix R1 first, then R3 to R5 and R7 to R9, each with a regression test; re-run the two scripts;
then `run_gates.py` (R2).
