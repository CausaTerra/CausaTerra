# Code Review 3: re-review of R4, R9, and R12 fixes

Reviewed: `82c5278` (merged in PR #11 at `24ed460`; `HEAD` is `4a060db`, docs/validation/history only since `24ed460`), 2026-12-16. Independent session (did not design, write, or fix the work). Product code and tests were not modified.

## Verdict: Approve

No Blocker, Major, or Minor open findings. R4, R9, and R12 from [code review 2](code2.md) are verified against the committed code, callers, and regression tests. One pre-existing `Note` (R13) remains open and non-blocking. No over-correction or new defect was found in the R4, R9, or R12 changes.

| Severity | Open | IDs |
|---|---|---|
| Blocker | 0 | |
| Major | 0 | |
| Minor | 0 | |
| Note | 1 | R13 |

## Evidence

| Check | Result |
|---|---|
| `run_gates.py --check .engineering/work/v01x-provenance-deposit/evidence.json --tier T2` | `CURRENT: PASS` at tier T2 (recorded `2026-12-16T12:39:27+00:00`, commit `24ed460`) |
| `.venv\Scripts\python.exe -m pytest -q` | 543 passed, 1 skipped in 48.86s (Windows 11, Python 3.12.16) |
| `code1_probes.py` (in temp dir) | Exited 0; all Frictionless and `observed=False` unit-label probes passed |
| `code1_attack.py` groups `E` and `F` (in temp dir) | Exited 0; `e_forged_line`, `f10_con`, `f10_conin`, `f_forged_then_fail`, `f_study_root_link_outside` failed/warned cleanly without hangs or unescaped controls |
| Targeted probes for R4, R9, R12 (in temp dirs) | Confirmed `CON`/`CONIN$`/`AUX`/`PRN`/`NUL` artifacts fail without hanging; real `econometrics.py:421` collinear-dropped message with `\n`, `\x1b[8m`, and `\u202e` is prefixed with `[RUN]` and escaped; in-memory panel emits `"not checked"` warning and missing input `sha256` fails |

## Re-reviewed Rows (from Code Review 2)

| ID | Status | What was checked |
|---|---|---|
| R4 | **Verified** | `_Check.artifacts` (`src/causaterra/core/manifest.py:564`) now checks `if not path.is_file():` before calling `_digest`, matching `_Check.config` (`:479`), `_Check.inputs` (`:494`, `:515`), `_Check.tables` (`:550`), and `rerun._panel` / `rerun` (`src/causaterra/core/rerun.py:92`, `:97`, `:161`). `tests/test_verify.py:575-592` covers `CON` on Windows (and `os.mkfifo` elsewhere) from `out_dir`; probe confirmed `CON`, `CONIN$`, `AUX`, `PRN`, and `NUL` artifacts fail cleanly without opening a device. Also closes the README accuracy note noted under R11 in `code2.md`. |
| R9 | **Verified** | `verify_manifest_cli` (`src/causaterra/cli.py:78-80`, `:112-128`) captures `stdout` and `stderr` during `rerun(...)` in a `try ... finally` block, splits lines, prefixes each with `  [RUN] `, and passes all `[RUN]`, `[WARN]`, and `[ERROR]` lines through `_printable` (`c if c.isprintable() else repr(c)[1:-1]`). `tests/test_rerun.py:293-308` tests this via a monkeypatched `Study.run`; targeted probe through the real `econometrics.py:421` collinearity print with `\n`, `\x1b[8m`, and `\u202e` in the outcome column confirmed all control/bidi bytes are escaped and no forged `[Verify] PASSED` line appears. |
| R12 | **Verified** | `_Check.config` (`src/causaterra/core/manifest.py:467-474`) warns `"Config not checked: a hash was recorded without a path."` when `config_path` is empty/null with a hash, and warns `"Config not checked: ... (no hash was recorded)."` when `config_sha256` is missing. `_Check.inputs` (`:502-509`) warns `"Input not checked: the panel was passed in memory."` for `IN_MEMORY` (when `--panel` is not supplied) and `"Input not checked: no path was recorded."` for empty/null paths; missing `sha256` on a located input or artifact still fails (`:519`, `:568`). Covered by `tests/test_verify.py:595-612`. |
| R1–R3, R5–R8, R10–R11 | **Verified** | Confirmed unchanged since `code2.md` verification (`82c5278` matches the reviewed fixes; `evidence.json` is current for `24ed460` at tier T2; `code1_probes.py` and `code1_attack.py` groups `E`/`F` pass). |

## Protected Strengths Register

| ID | Strength | After `82c5278` / `24ed460` |
|---|---|---|
| S1 | Recorded paths are judged by their text before any filesystem call | Held (`src/causaterra/core/manifest.py:397-454`, `:524-542`) |
| S2 | No computed hash is ever printed | Held (`src/causaterra/core/manifest.py:456-571`, `src/causaterra/core/rerun.py:97-99`) |
| S3 | `plain_name` sits at the two writers | Held (`src/causaterra/analyses/base.py:202`; writers untouched in `82c5278`/`24ed460`) |
| S4 | `--rerun` drops the sender's `config_path`, `panel_path`, `out_dir` and `extract`, and checks the panel hash first | Held (`src/causaterra/core/rerun.py:133-141`) |
| S5 | A wrong-typed path field is refused, not used | Held: truthy non-strings are refused (`_find`, `_output`), and empty/null values warn "not checked" without filesystem access |

## Action Matrix

| ID | Severity | Lens | Finding | Evidence (file:line or reproduction) | Required action | Status |
|---|---|---|---|---|---|---|
| R4 | Minor | Security | Console device named as an artifact hung `verify` | `src/causaterra/core/manifest.py:564`; `tests/test_verify.py:575-592` | Read only `path.is_file()` | Verified |
| R9 | Minor | Security | `--rerun` library prints could forge lines or emit terminal controls | `src/causaterra/cli.py:78-80`, `:112-128`; `tests/test_rerun.py:293-308` | Escape and prefix captured `--rerun` output with `_printable` | Verified |
| R12 | Minor | Reliability | In-memory panel and empty path with recorded hash skipped without warning | `src/causaterra/core/manifest.py:467-474`, `:502-509`; `tests/test_verify.py:595-612` | Warn `"not checked"` for in-memory panel and empty path with hash | Verified |
| R13 | Note | Test | AC13 names `preset_options`; no committed unit test passes a file name through `preset_options` | `tests/test_portable.py:16-28` | Add a unit test or drop `preset_options` from AC13 if no preset option names a file | Open |

## Not Reviewed

- `2df838c` (WikiRate identifier docstring warning and `notes`/work artifact in `.engineering/work/wikirate-identifier-check/`) and `4a060db` (`VALIDATION.md`, `README.md` WikiRate note, `scripts/export_dev_history.py`, `docs/DEVELOPMENT_HISTORY.csv`), beyond confirming neither modified `manifest.py`, `rerun.py`, `cli.py`, `keys.py`, or `datapackage.py`.
- Linux/macOS execution and Python 3.11 (all local checks ran on Windows 11 with Python 3.12.16; the file-symlink test `test_a_linked_artifact_that_leaves_the_folder_is_refused` was skipped on Windows and relies on Ubuntu CI).
- `code1_attack.py` groups `A`–`D` were not re-run in this session (groups `E`–`F` and `code1_probes.py` ran; `A`–`D` are covered by the passing `pytest` suite and `code2.md`).
- Items already listed as out of reach in `code1.md` and `code2.md` (`pandas` 2.x, `numpy` 1.x, `pip-audit`, resource exhaustion, second-model review, third-party analyses).

## Decisions for the Author

- **R13 (`Note`):** `carbon_accounting` accepts no file-name options in `preset_options` (`VALIDATION.md` verified a custom preset forwarding `table`). Decide whether to add a committed test in `tests/test_portable.py` or keep R13 as a `Note` for `0.1.1`.
- **Gate check:** Run `run_gates.py` again if any file is modified before tagging `v0.1.1` (e.g., adding this review file or bumping the version); otherwise `release-captain` can proceed after confirming CI is green on Ubuntu and Python 3.11.
