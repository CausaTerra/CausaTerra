# Plan: v0.1.x portable provenance, deposit description and unit guard

Requirements and criteria: [SPEC.md](SPEC.md).

## 1. Goals and Success Measures

AC1 to AC12 pass in CI on Ubuntu and Windows with Python 3.11 and 3.12, and the golden tables do not move.

## 2. Architecture Overview

```mermaid
flowchart LR
    S["Study folder<br/>config, panel"] --> R["Study.run"]
    H["Data home<br/>.env holds keys"] --> E["extract_panel"] --> S
    R --> M["run_manifest.json + tables"]
    E --> D["public panel + datapackage.json"]
    P["core/portable"] -.every written path.-> M
    P -.every written path.-> D
    subgraph trust["May come from someone else"]
        M
    end
    M --> V["verify / verify --rerun<br/>(temporary folder)"]
```

Key decision: [ADR 0001](../../adr/0001-portable-paths-in-provenance.md).

## 3. Milestones

| Milestone | Ends with | Exit |
|---|---|---|
| M1 Portable records | A run copied elsewhere verifies | AC1 to AC4, AC12 |
| M2 Re-run | `--rerun` passes on the copy and fails on a change | AC5 to AC7 |
| M3 Deposit and units | A validated deposit; the guard raises | AC8 to AC11 |

## 4. Build Slices

| Slice | Milestone | Delivers | ACs | Files or modules | Test that proves it | Depends on | Status |
|---|---|---|---|---|---|---|---|
| 1 | M1 | Spike: `frictionless` installs on both Python versions and accepts a hand-written descriptor; record the version | AC8 risk | none kept | Spike output in the work folder | - | [ ] |
| 2 | M1 | `core/portable.py`; manifest `1.1` portable on save; `verify` resolves `study_root`; `0.1.0` fixture | AC2, AC3, AC12 | `core/portable.py`, `core/manifest.py`, `core/study.py`, `cli.py` | `tests/test_portable.py` | - | [ ] |
| 3 | M1 | Provenance, public-deposit manifest and report made portable; full leak scan | AC1 | `warehouse/extract.py`, `reporting/bundle.py` | Leak scan over an extract plus run | 2 | [ ] |
| 4 | M1 | `command` and `environment` | AC4 | `core/manifest.py`, `cli.py` | Manifest field tests | 2 | [ ] |
| 5 | M2 | `causaterra-verify --rerun`, shared tolerances, path and name refusals | AC5, AC6, AC7 | `core/rerun.py`, `cli.py`, `tests/test_golden.py` (imports tolerances, values unchanged) | `tests/test_rerun.py` | 2, 4 | [ ] |
| 6 | M3 | `datapackage.json`; `frictionless` in the `dev` extra | AC8, AC9 | `core/datapackage.py`, `warehouse/extract.py`, `pyproject.toml` | Validator test | 1, 3 | [ ] |
| 7 | M3 | `UnitError`, `convert_units`, `unit_cols` | AC10, AC11 | `core/units.py`, `core/keys.py` | `tests/test_units.py` | - | [ ] |
| 8 | M3 | README (reproducibility, limits), development record entry | all | `README.md`, `docs/DEVELOPMENT_RECORD.md` | Read-through against behaviour | 2 to 7 | [ ] |

## 5. Risk Register

| ID | Risk | Likelihood | Impact | Early warning sign | Mitigation | Owner lens |
|---|---|---|---|---|---|---|
| K1 | A path or account name still reaches a published file | Medium | High | A new output field | Scan all files, not named fields (AC1) | Security |
| K2 | Re-run differs across platforms and is not trusted | Medium | Medium | CI differs between Ubuntu and Windows | Golden tolerances; report the largest difference | Test |
| K3 | Validator cannot install or rejects the current spec | Low | Medium | Slice 1 fails | Fall back to a JSON-schema check and record the deviation | Architecture |
| K4 | Guard is opt-in and a mismatch passes unnoticed | Medium | Medium | Mixed `currency` without `unit_cols` | State the limit in README; revisit at `joint_tradeoff` | Data |

## 6. Reviews and Sign-off

| Gate | Who |
|---|---|
| Design review, before slice 1 | `architecture-review-board design v01x-provenance-deposit`, fresh session |
| Spec and plan; unit guard scope; no foreign keys | Maintainer, approved 2026-12-16 |
| Code review and `red-team` on a hostile manifest, after slice 8 | Fresh session |
| Release | Maintainer |

## 7. Definition of Done

`unit` and `independence` gates green on the final code, CI green on the same commit, AC1 to AC12 demonstrated, no open
Blocker or Major, README limits accurate.

## 8. Rollout and Operations

No service. Merge and release `0.1.1` only when the maintainer asks, from a green commit. Rollback: revert.

## 9. Open Questions and Assumptions

See SPEC.md. The two maintainer decisions were made on 2026-12-16; the two assumptions stand.
