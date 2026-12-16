# Design Review 2

- Reviewed: the revised `SPEC.md`, `PLAN.md` and ADR 0001 (uncommitted, on `8df519e`) against the code at `8df519e`, 2026-12-16
- Verdict: **Revise** (0 Blocker, 4 Major, 2 Minor)
- Independence: fresh session; the reviewer did not write the spec, plan, ADR or review 1

The revision closes nine of the ten findings, and the problem and scope are still right. Four contracts remain wrong or
open: two would stop honest runs from verifying or re-running, one leaves the read protection to the manifest's author,
and one lets a unit be lost. All are text changes to the spec and plan.

## Protected Strengths Register

All six survived the revision.

| ID | Strength |
|---|---|
| S1 | One portable manifest and provenance file, with no private twin that could be uploaded by mistake (ADR 0001). |
| S2 | `--rerun` hashes the panel before computing, writes to a temporary folder and leaves the original outputs alone. |
| S3 | A manifest is treated as untrusted data: analyses and adapters by registered name only, the recorded command never executed. |
| S4 | One shared tolerance definition for golden tests and `--rerun`, with the golden values unchanged. |
| S5 | Units are refused, never converted across currencies, price years or GWP vintages; non-goals are explicit. |
| S6 | The unverified `frictionless` assumption is checked by a spike before code depends on it. |

## Action Matrix

`Verified` means the design text now answers the finding. There is no code yet.

| ID | Severity | Lens | Finding | Evidence (file:line or reproduction) | Required action | Status |
|---|---|---|---|---|---|---|
| D1 | Blocker | Security | `--rerun` could write outside its folder. | `plain_name` at both writers that take spec values; AC13 | - | Verified |
| D2 | Major | Security | Reopened. The root rules for `1.1` are sound, but the manifest chooses which rules apply. (a) A manifest that says `1.0`, or omits `schema_version` (today's default is `1.0`), keeps the old input resolution: any absolute path is read and only the name `.env` is refused. The sentence "No message prints a computed hash" and the plain-name rule sit in the `1.1` paragraph, so a `config_path` naming any private file would still have its SHA-256 printed, against R7. AC14 cannot catch this, because it is written around `study_root`. (b) "A file is read only if its resolved path ... is inside" resolves first: on Windows, resolving or testing a UNC path from a hostile manifest contacts that server, which can send the user's NTLM credentials (not reproduced here). | `core/manifest.py:149-150`, `:167-177`, `:184-192`, `:215-217`; SPEC "Verify and re-run" | Apply "no computed hash", plain names and the dot-file and dot-folder refusal to every schema. Say what a missing or unknown `schema_version` means. Reject absolute, UNC and drive-relative recorded paths by their text, before any filesystem call (for `1.1`, all of them; for `1.0`, at least UNC). Add a hostile `1.0` manifest to AC14. | Fixed |
| D3 | Major | Architecture, API | Base of relative paths and the study folder. | "Paths" table; AC3. See D12 for a consequence of the new definition. | - | Verified |
| D4 | Major | Data, Security | Paths as dictionary keys. | `study_inputs` list; AC16 | - | Verified |
| D5 | Major | Test, Data | Adapter inputs on re-run. | `--rerun` refuses; `verify` warns; AC15 | - | Verified |
| D6 | Major | Data | Unit guard contract. | "Units"; AC10. See D13 for the output unit. | - | Verified |
| D7 | Minor | Test | Leak scan could pass on a leak. | AC1 | - | Verified |
| D8 | Minor | Data | Data package edges. | "Data package"; AC8 | - | Verified |
| D9 | Minor | Test | Tolerance by table name. | Keyed on the analysis name; `analyses/robustness.py:97` | - | Verified |
| D10 | Minor | API | Every string treated as a path. | Listed path fields, then a sweep | - | Verified |
| D11 | Major | Architecture, Test | Output files are held to the input roots. The read rule covers every file, and the only roots are the study folder and data home. With `--out-dir` outside both (another drive, a temporary folder), every table and artifact in the manifest's own folder is outside the roots, so an honest run fails `verify`. The failure-mode row says only inputs become "not checked". | SPEC "Verify and re-run", AC14 ("input or artifact path"); `cli.py:40-52` allows any `--out-dir` | Give tables and artifacts their own root, the manifest's folder (plain names already keep them there; a link that leaves it is refused). Keep study folder and data home for config and inputs. Add an AC: `--out-dir` outside the study folder, then `verify` checks the artifacts and passes. | Fixed |
| D12 | Major | API, Data | `--rerun` refuses an ordinary layout. With `config/study.yaml` and `panel: ../data/panel.csv`, which works today, the study folder is `config/`, the panel is outside it and is recorded as `<external>/panel.csv`, and step 1 refuses. `--root` cannot help, because the location is already gone from the manifest. R3 is not met for such a study, and AC3 and AC5 would pass without ever trying it. | `cli.py:40-41` resolves the panel against the config's folder; SPEC "Study folder", "`--rerun`, in order" step 1 | Simplest: let `verify` take `--panel FILE` for an input it cannot locate, accepted only when its SHA-256 equals `input_files[0]`; refuse only when none is given or the hash differs. Add this layout to AC5 and adjust AC15. | Fixed |
| D13 | Major | Data | The output unit is undefined when only one side of a ratio is declared. `<out_col>_unit` is given for "the value's unit, or `numerator/denominator` when both are declared". A declared currency over an undeclared count (revenue per employee) is checked within a group, but with no output unit a later roll-up across firms in different currencies passes. | SPEC "Units"; `core/keys.py:358-405` | Say what is emitted with one side declared (for example `EUR/?`), so the next roll-up still refuses a mix. Add this case to AC10. | Fixed |
| D14 | Minor | Test | A run's own manifest can be refused: `record_artifacts` records every file in the output folder, dot files included (`.gitkeep`, `.DS_Store`), and the new rules refuse dot files. | `core/manifest.py:123-131`; SPEC "Verify and re-run" | Skip dot files when recording. Test with one in the output folder. | Fixed |
| D15 | Minor | API | `convert_units` has an AC and no contract: no signature, no statement of what happens to the `<column>_unit` column, and "exactly" cannot hold in floating point for factors such as kWh to GJ. | SPEC AC11; the "Units" design section does not mention it | Give the signature and effect on the unit column; state a tolerance in AC11. | Fixed |

## Not Reviewed

- No code to review. Only the `independence` gate was run, over the tree including this file.
- `frictionless` and Data Package version 2 were not checked against their documentation (slice 1 covers this).
- The roadmap in `notes/` was not read, so agreement with its section 5.2 is not confirmed.
- D2(b) was not reproduced against a server; it rests on known Windows behaviour.
- Entry-point analyses and metrics from other packages, which run their own code during a re-run, were not assessed.

## Decisions for the Author

- D2: holding `1.0` manifests to the new roots would break AC12 for absolute paths outside them. Keeping the old
  resolution while never printing a hash keeps AC12; the remaining exposure is the pass or fail answer, which only the
  person running `verify` sees.
- D12: the alternative is to define the study folder as the common parent of the config and panel. It needs no new
  option, but it widens what `verify` may read and depends on where files happen to sit.
- `red-team` after slice 9 should include a hostile `1.0` manifest as well as a hostile `1.1` manifest and spec.
