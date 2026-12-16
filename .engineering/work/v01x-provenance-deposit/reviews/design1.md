# Design Review 1

- Reviewed: `SPEC.md`, `PLAN.md` and ADR 0001 against the code at `8df519e`, 2026-12-16
- Verdict: **Revise** (1 Blocker, 5 Major, 4 Minor)
- Independence: fresh session; the reviewer did not write the spec, plan or ADR

The problem is the right one and the scope is close to the smallest adequate. The verdict rests on contracts that the
design states wrongly or leaves open. All can be fixed in the spec and plan before slice 1.

## Protected Strengths Register

| ID | Strength |
|---|---|
| S1 | One portable manifest and provenance file, with no private twin that could be uploaded by mistake (ADR 0001). |
| S2 | `--rerun` hashes the panel before computing, writes to a temporary folder and leaves the original outputs alone. |
| S3 | A manifest is treated as untrusted data: analyses and adapters by registered name only, the recorded command never executed. |
| S4 | One shared tolerance definition for golden tests and `--rerun`, with the golden values unchanged. |
| S5 | Units are refused, never converted across currencies, price years or GWP vintages; non-goals are explicit. |
| S6 | The unverified `frictionless` assumption is checked by a spike before code depends on it. |

## Action Matrix

| ID | Severity | Lens | Finding | Evidence (file:line or reproduction) | Required action | Status |
|---|---|---|---|---|---|---|
| D1 | Blocker | Security | `--rerun` on someone else's manifest can write files anywhere. The design says "Re-run and verify only read files and hash them", but re-run executes `manifest.spec`, where an analysis `table` or `figure` parameter (also reachable through `preset_options`, to be checked) becomes an output path. An absolute or `../` value leaves the temporary folder and overwrites an existing `.csv`; `figure` does the same for `.pdf`/`.png`. "Table and artifact names must be plain file names" does not say the spec's parameters are covered. | `analyses/base.py:199-200`, `analyses/event_study.py:76`. Reproduced in the scratchpad: a `StudySpec` with `analyses: [{name: coverage, table: <absolute path>/victim}]` replaced the content of an existing `victim.csv`. The `figure` case is from code reading. | Correct the security statement. Require the check where files are written (`write_table` and the figure writer reject any name that is not a plain file name), so every caller and every spec key is covered, or validate every name in the rebuilt spec before anything runs. Add an AC with a hostile spec (absolute and `../`, table and figure) that asserts nothing outside the temporary folder changes. | Fixed |
| D2 | Major | Security | The containment rule trusts its own input. "A path that resolves outside `study_root` and the data home is refused", but `study_root` comes from the manifest: `../../../..` makes the whole drive "inside". The data home, which holds `.env`, is also allowed, and `1.0` manifests keep unrestricted resolution. Mismatch messages print the file's real SHA-256. | `core/manifest.py:174`, `:192`, `:217`; SPEC "Security and Data", "Verify" row | Anchor the roots in something the verifier controls: the manifest's folder or an explicit `--root`. Limit how far a recorded `study_root` may climb. Never read the data home's `.env`. Say what `--rerun` does with a `1.0` manifest. Add a hostile-`study_root` test. | Fixed |
| D3 | Major | Architecture, API | Relative paths have no defined base, and "study folder" has no definition. `config_path` and a `--panel` override are stored as typed, relative to the current directory; `spec.panel_path` is relative to the config's folder; the design only rewrites absolute paths and then resolves against `study_root`. So `causaterra-run --config mystudy/study.yaml` records a path that `verify` looks up as `<study_root>/mystudy/study.yaml`, which fails AC3 and AC5. An API run with a DataFrame or a hand-built `StudySpec` has no config folder at all. In a command, `--config=<absolute>` and `argv[0]` are not caught by a whole-string test; a relative `../..` value can also carry the account name (R1). | `cli.py` (`panel_override=args.panel`), `core/spec.py:361-362`, `core/manifest.py:82`, `:91`, `core/study.py:172` | State the base for each path field; resolve to absolute in memory before making portable; define the study folder, including when there is no config (and what `verify` reports then); define how `--opt=value` and `argv[0]` are recorded. Test with a relative `--config` and `--panel` run from the parent folder. Name the field `--rerun` takes the panel from (`input_files`, not `spec.panel_path`). | Fixed |
| D4 | Major | Data, Security | `portable` "walks dicts, lists and strings", but provenance uses paths as dictionary **keys**. Rewriting keys also makes two external files with the same name collide (`<external>/universe.csv`), silently dropping one input's hash. | `warehouse/extract.py:206` | Change `study_inputs` to a list of `{path, sha256, size_bytes}` records (part of schema `1.1`, so say how readers treat the old shape), or specify key rewriting with collision handling. Test two external inputs with one name. | Fixed |
| D5 | Major | Test, Data | The failure mode "Re-run cannot find the input; error names the adapter" is false. A missing adapter file returns `None` and the overlay is skipped with no error. Adapters read `data/raw` under the current directory and their files are not in `input_files`, so re-running from elsewhere drops the columns or picks up a different file, and nothing hashes it. | `plugins/overlay.py:37-38`, `plugins/base.py:17-19`, `core/study.py:172` (only the panel is recorded) | Either record each adapter file as an input with its hash, and make `--rerun` fail when a recorded adapter does not load; or make `--rerun` refuse studies with adapters in `0.1.1`. Update the failure-mode row and add a test. | Fixed |
| D6 | Major | Data | The unit guard's contract is incomplete (R5, AC10). (a) Unclear whether "two different values" is checked per group or over the whole frame; a frame-wide check blocks a valid per-firm rollup of firms with different currencies. (b) `ratio_of_sums` has no `value_col`, and `weight_col` is not covered, so mixed currencies in a denominator or in revenue weights pass. (c) The shape of `unit_cols` is not given. The package's own sources name the column `currency`, so the `<value_col>_unit` rule will not fire for them. | `core/keys.py:358-405`; `warehouse/brreg.py:56`, `warehouse/cvm.py:59` | Specify `unit_cols` as a mapping from value, weight, numerator and denominator columns to unit columns; say which combinations must agree (within a group for each column, across groups for the output column, since one column of sums in mixed currencies is also mixed, or why not); add ACs for a ratio, a weighted mean and a two-currency, two-firm frame. | Fixed |
| D7 | Minor | Test | The AC1 leak scan can pass while a path leaks: JSON stores `C:\...` with doubled backslashes, so a substring test for the folder does not match. The canary key is never put on a route that could reach output, so that half proves nothing. | Checked: `str(Path.home()) in json.dumps(...)` is `False` on Windows | Scan parsed JSON values and keys, plus text with both separators; put the canary where it could travel (a command argument or `recipe_options`), or drop the claim. | Fixed |
| D8 | Minor | Data | `datapackage.json` edges are open: Parquet public panels (AC8 covers CSV only); a primary key that the `columns` option drops or that is not unique; a fixed file name that a second extract in the folder overwrites; licence and attribution fields. | `warehouse/extract.py` (`columns` selection, public panel naming) | Say what happens in each case; put the verdict's attributions in the descriptor. | Fixed |
| D9 | Minor | Test | Tolerances are chosen by table name (`heckman`), but the `table` parameter renames a table, so a renamed probit table would be compared tightly and fail on another platform. | `tests/test_golden.py` (`ITERATIVE_TABLES`), `manifest.tables[].analysis` | Key the loose tolerance on the recorded analysis name. Also state that `<in-memory-panel>` manifests cannot be re-run. | Fixed |
| D10 | Minor | API | Walking every string conflicts with "labels and column names are kept as written": on Linux any value starting with `/` is absolute. | SPEC "Design" and "Security and Data" | Say whether free text is exempt, or list the fields that hold paths and let the leak scan guard the list. | Fixed |

## Not Reviewed

- No gates were run for this design review, and there is no code to review.
- `frictionless` and Data Package version 2 were not checked against their documentation (slice 1 covers this).
- The roadmap in `notes/` was not read, so agreement with its section 5.2 is not confirmed.
- Entry-point plugins from other packages, which run their own code during a re-run, were not assessed.

## Decisions for the Author

- D5: record and hash adapter inputs (more work, re-run covers adapter studies) or refuse `--rerun` for them in `0.1.1`
  (smaller, honest limit). The second fits the "smallest adequate" test.
- D6: whether the declared-units scope (already approved) should also cover weights and denominators. This review
  treats it as yes, because R5 says an aggregation over mixed units raises where units are declared.
- D1 and D2 change the threat model, so `red-team` after slice 8 should include a hostile manifest with a hostile spec.
