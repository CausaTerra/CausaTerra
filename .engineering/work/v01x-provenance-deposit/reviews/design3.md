# Design Review 3

- Reviewed: `SPEC.md`, `PLAN.md` and ADR 0001 at `d9b675d`, against the code at the same commit, 2026-12-16
- Verdict: **Revise** (0 Blocker, 1 Major, 1 Minor)
- Independence: fresh session; the reviewer did not write the spec, plan, ADR or reviews 1 and 2

D11 to D15 are answered, and the design is otherwise ready to build. One rule in the D2 fix does not do what it says on
Windows, and one narrower gap sits beside it. Both are a sentence in the spec and a case in AC14.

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
| D2 | Major | Security | Reopened, for the network-path rule only. "A network or device path (one starting with two separators)" misses the `\??\UNC\host\share` form, which starts with one. Windows follows it to the server. `1.0` keeps absolute paths, so a hostile `1.0` manifest still makes `verify` contact a server of the sender's choosing (the NTLM exposure of review 2). R6 and the ADR both say this is refused. The rest of D2 is answered. | On this machine (Python 3.12.16), `Path(r"\??\UNC\127.0.0.1\C$\Windows\win.ini").exists()` returns `True`, and so does the forward-slash spelling; neither starts with two separators. Loopback only; no remote server was contacted. `core/manifest.py:169`, `:185` test the recorded path directly. | On Windows, refuse in every schema any recorded path that starts with a separator (this covers UNC, `\\?\`, `\??\` and drive-less rooted paths). Keep the two-separator rule elsewhere. Drive-letter paths keep `1.0` behaviour. Name the drive-less rooted case in the release notes and add the `\??\UNC\` form, both spellings, to AC14. | Fixed |
| D16 | Minor | Security | The dot-folder refusal applies to parts *below* a root, but the manifest picks the name of the study folder itself. `study_root: "../../.ssh"` is an allowed form; a manifest two folders below the home directory can then name `id_rsa`, and `.aws` with `credentials` works the same way. No hash is printed, so only the person running `verify` sees pass or fail. | SPEC "Paths" (`study_root` forms) and "Verify and re-run" ("no part below that folder starts with `.`") | Treat a recorded `study_root` whose name part starts with `.` as none (`--root` still works). Add it to AC14. | Fixed |
| D11 | Major | Architecture, Test | Output files held to the input roots. | Tables and artifacts read from the manifest's folder; AC17 | - | Verified |
| D12 | Major | API, Data | `--rerun` refused an ordinary layout. | `verify --panel` matched by hash; AC5, AC15 | - | Verified |
| D13 | Major | Data | Output unit with one side declared. | `EUR/?`; AC10 | - | Verified |
| D14 | Minor | Test | A run's own manifest could be refused. | `record_artifacts` skips dot files; AC18 | - | Verified |
| D15 | Minor | API | `convert_units` had no contract. | "Units"; AC11 | - | Verified |

D1 and D3 to D10 were verified in review 2 and the revision did not undo them.

## Not Reviewed

- No code to review. No evidence file exists for this work item, and the `unit` gate was not run.
- `frictionless` and Data Package version 2 were not checked (slice 1 covers this). Include its Parquet support in the
  spike, since AC8 depends on it.
- The roadmap in `notes/` was not read, so agreement with its section 5.2 is not confirmed.
- `ReportBundle.from_dir` on a folder from someone else reads table names unchecked. It is not a `verify` path, so it is
  left for `red-team`.
- Entry-point analyses and metrics from other packages, which run their own code during a re-run, were not assessed.
- Checked and sound: `StudySpec` survives `to_dict` then `from_dict` for seven design and panel variants (flat, none,
  on/off, continuous dose, no regime, `panel:` block, no time column); no built-in analysis parameter found that reads a
  file.

## Decisions for the Author

- This is the third round without approval. There is no dispute about direction, only the two text changes above.
  Recommended: make them, then start slice 1, and have the code review and `red-team` after slice 9 check them on real
  code, instead of a fourth design review. The alternative is another design review first.
- The spec does not say whether a recorded input that lies inside a known root but is missing stays an error, as it is
  today (`core/manifest.py:186`), or becomes "not checked". Keeping the error is assumed here.
