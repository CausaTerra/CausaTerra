# Code Review 2: fixes for code review 1

Reviewed: uncommitted changes on `60027a1`, 2026-12-16. Independent session (did not design, write or fix the work).
Product code and tests were not changed.

## Verdict: Approve with Minor

No Blocker or Major. Nine of the eleven rows of [code review 1](code1.md) are verified. R4 and R9 are reopened: each fix
covers the cases it tested and leaves one path open. One new Minor and one Note. None of the open items makes a changed
file or number pass as unchanged.

| Severity | Open | IDs |
|---|---|---|
| Blocker | 0 | |
| Major | 0 | |
| Minor | 3 | R4, R9 (reopened), R12 |
| Note | 1 | R13 |

## Fixes applied, 2026-12-16 (by the code review 1 session, so not verified)

R4, R9 and R12 are marked Fixed. Six tests were added and failed before the fixes. R4: artifacts and tables must be
regular files. R9: what the library prints during `--rerun` is held back and shown escaped, each line marked `[RUN]`.
R12: an in-memory panel, and a recorded hash with no path, are reported as not checked. R13 is left open. Gates at T2
passed with 543 tests passed and 1 skipped. No independent review has looked at these three changes.

## Evidence

| Check | Result |
|---|---|
| `run_gates.py --check evidence.json --tier T2` | CURRENT: PASS (recorded 2026-12-16T11:23:08+00:00) |
| `python -m pytest -q` (Windows 11, Python 3.12.16, pandas 3.1.2, numpy 2.5.5) | 537 passed, 1 skipped |
| The four changed test files run against the code of `60027a1` | 25 failed, 152 passed, 1 skipped |
| `code1_attack.py`, `code1_probes.py`, re-run into empty folders | no traceback or hang; results as recorded in code1 |
| Skipped test | `test_a_linked_artifact_that_leaves_the_folder_is_refused` (this account cannot create file links) |

The skill's `/security-review` was not used; the security lens was done by hand.

## Code review 1 rows

| ID | Status | What was checked |
|---|---|---|
| R1 | Verified | All five roll-up groupings in `core/keys.py` use `_GROUPS` (`observed=True`); the other two group an integer group number. With `observed=False` as the default, labels stay on their rows. Not run on pandas 2 |
| R2 | Verified | Evidence is current for this tree. It will be stale after the commit: run the gates again then |
| R3 | Verified | A junction is refused when spelled `data`, `data.`, `data `, `data...` and `DATA`. Only the last part can be a link: the `..` parts are applied to an already resolved folder |
| R4 | **Open** | Fixed for config and inputs, not for artifacts (below) |
| R5 | Verified | Shape check plus wrong-typed inner values (`study_root`, `config_sha256`, `schema_version`, table and artifact names, `environment`, a 9,000-digit number): no traceback |
| R6 | Verified | The relabelled-`heckman` case fails and names both analyses |
| R7 | Verified | README and the PASSED output say only CSV tables are compared |
| R8 | Verified | The three listed cases fail or warn. Other silent skips remain (R12) |
| R9 | **Open** | Fixed for the report `verify` prints, not for text the library prints during `--rerun` (below) |
| R10 | Verified | A Parquet `timedelta64` column is declared `duration` and validates |
| R11 | Verified | The README sentence matches the code now that the link is refused. Its new "reads only regular files" is wrong until R4 closes |

## Protected Strengths Register

| ID | Strength | After the fixes |
|---|---|---|
| S1 | Recorded paths are judged by their text before any filesystem call | Held. `study_root` is form-checked before `os.readlink`, which does not follow the link |
| S2 | No computed hash is ever printed | Held. New messages carry names, analysis labels and exception types only |
| S3 | `plain_name` sits at the two writers | Held (not touched; spec name attacks still refused) |
| S4 | `--rerun` drops the sender's `config_path`, `panel_path`, `out_dir` and `extract`, and checks the panel hash first | Held |
| S5 | A wrong-typed path field is refused, not used | Held: never used. Empty values (`null`, `[]`) are skipped without a word (R12) |

## Action Matrix

| ID | Severity | Lens | Finding | Evidence (file:line or reproduction) | Required action | Status |
|---|---|---|---|---|---|---|
| R4 | Minor | Security | `verify` still waits on the console when an **artifact** is named `CON`, `CONIN$` or `AUX` | `core/manifest.py:558-561`: `exists()`, then `_digest` | Read only `path.is_file()`; add the artifact case to `test_only_a_regular_file_is_read` | Fixed |
| R9 | Minor | Security | `--rerun` prints a column name from the sender's files raw, so a PASSED line can still be forged and later text hidden | `econometrics.py:421`, reached from `core/rerun.py:141` | Print `{y_col!r}`, or capture the library's output during the re-run and pass it through `_printable` | Fixed |
| R12 | Minor | Reliability | `verify` says "all hashes ... verified" when a recorded hash was skipped without a warning | `core/manifest.py:502-503`, `:467-468` | Warn "not checked" for an in-memory panel; refuse or warn on an empty path that has a hash | Fixed |
| R13 | Note | Test | AC13 names `preset_options`; no test passes a file name through it | `tests/test_portable.py:17-28` | Add a case, or drop the words from AC13 if no preset option names a file | Open |

### R4: artifact named as a console device

Add `{"name": "CON", "sha256": "0"}` to `artifacts`, then, **from the output folder**:

```powershell
causaterra-verify --manifest run_manifest.json
```

The process does not end. `faulthandler` shows it in `sha256_file` (`manifest.py:49`), called from `artifacts`
(`manifest.py:561`). Reproduced for `CON`, `CONIN$` and `AUX`, schema `1.0` and `1.1`; `NUL` is refused. For all three,
`Path(name).exists()` is true and `is_file()` is false, so the one-line guard used elsewhere is enough. With the default
`--manifest outputs\run_manifest.json` the same names are reported missing on this Windows 11. It passes nothing falsely.
By reading only, a FIFO among the artifacts would block in the same way on Linux (not run).

### R9: output from the re-run itself

A panel whose outcome column is named `y`, newline, `[Verify] PASSED: forged by a column name`, `ESC[8m`, with two
identical controls so that one is dropped as collinear. Raw output of `causaterra-verify --rerun`:

```text
[Collinear Dropped | y
[Verify] PASSED: forged by a column name<ESC>[8m] Absorbed by FEs: ['c2']
```

`<ESC>` stands for the real control character. The sender supplies both the panel and the spec, so both are theirs. The
exit code stays correct. The other print that takes spec text (`analyses/base.py:222`) uses `!r` and is safe.

### R12: hashes skipped in silence

- A genuine run from Python with an in-memory panel records its SHA-256. `verify` prints `PASSED` with no warning,
  although nothing compared that hash. `--rerun` does say why it cannot run.
- Setting `input_files[0].path` to `null`, `""` or `[]`, with a wrong hash, and `config_path` to `null`: `PASSED`, no
  warning.

These lines are older than the fixes; R8's fix did not reach them.

## Acceptance criteria and their tests

Not done in code review 1. "Covered" means a test asserts the behaviour; all of them pass at this tree.

| AC | Tests | Coverage |
|---|---|---|
| 1 | `test_leak_scan`: `test_no_written_file_names_a_local_folder`, `test_the_scan_catches_a_planted_leak` | Covered |
| 2 | `test_verify`: `test_an_external_panel_is_named_by_the_verifier` | Covered |
| 3 | `test_verify`: `test_a_moved_copy_verifies_from_another_folder` | Covered |
| 4 | `test_manifest_environment` (all) | Covered |
| 5 | `test_rerun`: `test_a_moved_copy_is_rerun_and_left_unchanged`, `test_a_panel_outside_the_study_folder_needs_panel` | Covered |
| 6 | `test_rerun`: altered value, altered panel, table missing from either side | Covered |
| 7 | `test_rerun`: `test_version_differences_are_warnings` | Covered |
| 8 | `test_datapackage`: field types, public deposit, no primary key; CI installs `.[dev]`, which has Frictionless | Covered (CI not run on these changes) |
| 9 | `test_datapackage`: `test_a_value_of_the_wrong_type_fails_validation` | Covered |
| 10 | `test_units`: mixed or missing per column role, two currencies, one-sided ratio | Covered |
| 11 | `test_units`: `test_convert_units`, `test_convert_units_refuses` | Covered |
| 12 | `test_verify`: the three `0_1_0` tests; `test_golden` | Covered |
| 13 | `test_portable`; `test_rerun`: `test_a_hostile_table_name_cannot_write_during_a_rerun` | `preset_options` not exercised (R13) |
| 14 | `test_verify`: hostile input, config, study root, output name; links; `1.0` dot files; schema; network paths | Covered; the file-link case is skipped on Windows and relies on Ubuntu CI |
| 15 | `test_rerun`: `test_what_cannot_be_rerun_is_refused_before_running` | Covered |
| 16 | `test_leak_scan`: `test_external_inputs_with_one_name_are_both_listed` | Covered |
| 17 | `test_verify`: `test_an_output_folder_far_from_the_study_needs_root_for_inputs` | Covered |
| 18 | `test_verify`: `test_dot_files_in_the_output_folder_are_not_recorded` | Covered |

## Not Reviewed

- Linux and macOS; nothing uncommitted has been through CI. The new tests have run on Windows only.
- pandas 2 and numpy 1 (R1 is proven by forcing `observed=False` on pandas 3).
- Windows 10, where device names are treated as devices in more places than on this machine.
- Warnings that pandas or numpy write to the error stream during `--rerun`.
- A very long artifact name on Linux, where `Path.exists` may raise (older than these changes; not run).
- A duration column stored as an Arrow type (`duration[pyarrow]`) is declared `string`; not validated against the file.
- Resource exhaustion, a dependency audit, a second-model review, and everything code review 1 listed as unchecked.

One oddity in this review's own probes: after the hanging R4 cases, two later cases timed out once. Nine repeats of
both passed in about 2.5 seconds each, and no process was left running. The cause was not established.

## Decisions for the Author

- R4, R9 and R12 can be fixed before `0.1.1` or accepted as known limits. R4 is one line and makes a README sentence
  true.
- R8's new rule fails a genuine run that wrote no table, figure or report. The SPEC records this under Rollout.

## Next step

`build-engineer` for R4, R9 and R12, then the gates on the final commit, then `release-captain`.
