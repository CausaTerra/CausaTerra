# Plan: v0.1.x portable provenance, deposit description and unit guard

Requirements and criteria: [SPEC.md](SPEC.md).

## 1. Goals and Success Measures

AC1 to AC18 pass in CI on Ubuntu and Windows with Python 3.11 and 3.12, and the golden tables do not move.

## 2. Architecture Overview

```mermaid
flowchart LR
    S["Study folder<br/>config, panel"] --> R["Study.run"]
    H["Data home<br/>.env holds keys"] --> E["extract_panel"] --> S
    R --> M["run_manifest.json + tables"]
    E --> D["public panel + descriptor"]
    P["core/portable"] -.every written JSON.-> M
    P -.every written JSON.-> D
    subgraph trust["May come from someone else"]
        M
    end
    M --> V["verify / verify --rerun<br/>(verifier's roots, temporary folder)"]
```

Key decision: [ADR 0001](../../adr/0001-portable-paths-in-provenance.md).

## 3. Milestones

| Milestone | Ends with | Exit |
|---|---|---|
| M1 Safe portable records | A run copied elsewhere verifies, and no name escapes the output folder | AC1 to AC4, AC12 to AC14, AC16 to AC18 |
| M2 Re-run | `--rerun` passes on the copy, fails on a change and refuses what it cannot do | AC5 to AC7, AC15 |
| M3 Deposit and units | A validated deposit; the guard raises | AC8 to AC11 |

## 4. Build Slices

| Slice | Milestone | Delivers | ACs | Files or modules | Test that proves it | Depends on | Status |
|---|---|---|---|---|---|---|---|
| 1 | M1 | Spike: `frictionless` installs on both Python versions, checks a primary key, reads a Parquet resource; record the version | AC8 risk | none kept | [Spike](spike-frictionless.md) | - | [x] |
| 2 | M1 | `plain_name` at the table and figure writers | AC13 (run) | `core/portable.py`, `analyses/base.py`, `econometrics.py` | Hostile-name test with sentinel files | - | [x] |
| 3 | M1 | Path fields and sweep; `core/home.py`; manifest `1.1`; `verify` with `--root`, `--home`, `--panel` and refusals; dot files not recorded; `0.1.0` fixture | AC2, AC3, AC12, AC14, AC17, AC18 | `core/portable.py`, `core/home.py`, `warehouse/home.py`, `core/manifest.py`, `core/study.py`, `cli.py` | `tests/test_portable.py`, hostile manifests | 2 | [ ] |
| 4 | M1 | Provenance and public-deposit manifest portable; `study_inputs` list; leak scan | AC1, AC16 | `warehouse/extract.py`, `reporting/bundle.py` | Leak scan over an extract plus run, with planted leaks | 3 | [ ] |
| 5 | M1 | `command` and `environment` | AC4 | `core/manifest.py`, `cli.py` | Manifest field tests | 3 | [ ] |
| 6 | M2 | `causaterra-verify --rerun`, shared tolerances, refusals | AC5, AC6, AC7, AC13 (re-run), AC15 | `core/rerun.py`, `cli.py`, `tests/test_golden.py` (imports tolerances, values unchanged) | `tests/test_rerun.py` | 3, 5 | [ ] |
| 7 | M3 | Data package descriptor; `frictionless` in the `dev` extra | AC8, AC9 | `core/datapackage.py`, `warehouse/extract.py`, `pyproject.toml` | Validator tests, CSV and Parquet | 1, 4 | [ ] |
| 8 | M3 | `UnitError`, `convert_units`, `unit_cols`, output unit column | AC10, AC11 | `core/units.py`, `core/keys.py` | `tests/test_units.py` | - | [ ] |
| 9 | M3 | README (reproducibility, limits, new refusals), development record entry | all | `README.md`, `docs/DEVELOPMENT_RECORD.md` | Read-through against behaviour | 2 to 8 | [ ] |

## 5. Risk Register

| ID | Risk | Likelihood | Impact | Early warning sign | Mitigation | Owner lens |
|---|---|---|---|---|---|---|
| K1 | A path or account name still reaches a published file | Medium | High | A new output format | Final sweep; scan all files (AC1) | Security |
| K2 | Re-run differs across platforms and is not trusted | Medium | Medium | CI differs between Ubuntu and Windows | Golden tolerances; report the largest difference | Test |
| K3 | Validator cannot install or lacks a needed check | Low | Medium | Slice 1 fails | Fall back to a JSON-schema check and record the deviation | Architecture |
| K4 | Guard is opt-in and a mismatch passes unnoticed | Medium | Medium | Mixed `currency` without `unit_cols` | State the limit in README; revisit at `joint_tradeoff` | Data |
| K5 | A hostile spec or manifest reaches a write or read path not covered | Low | High | A new writer or reader | Checks sit at the writers and the one read function; `red-team` | Security |

## 6. Reviews and Sign-off

| Gate | Who |
|---|---|
| Design review 1 (Revise), 2026-12-16 | [reviews/design1.md](reviews/design1.md) |
| Design review 2 (Revise), 2026-12-16 | [reviews/design2.md](reviews/design2.md) |
| Design review 3 (Revise), 2026-12-16; its two text changes applied, no fourth round (maintainer) | [reviews/design3.md](reviews/design3.md) |
| Unit guard scope; no foreign keys | Maintainer, decided 2026-12-16 |
| Code review and `red-team` on a hostile manifest and spec, after slice 9 | Fresh session |
| Release | Maintainer |

## 7. Definition of Done

`unit` and `independence` gates green on the final code, CI green on the same commit, AC1 to AC18 demonstrated, no open
Blocker or Major, README limits accurate.

## 8. Rollout and Operations

No service. Merge and release `0.1.1` only when the maintainer asks, from a green commit. Rollback: revert.

## 9. Open Questions and Assumptions

See SPEC.md. Four maintainer decisions were made on 2026-12-16; two assumptions stand.
