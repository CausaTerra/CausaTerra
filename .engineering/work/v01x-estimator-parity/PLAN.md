# Plan: v0.1.x estimator parity and pitfall examples

Requirements and criteria: [SPEC.md](SPEC.md).

## 1. Goals and Success Measures

AC1 to AC9 pass in CI on Ubuntu and Windows with Python 3.11 and 3.12 with no R installed; no file under `src/` changes.

## 4. Build Slices

| Slice | Milestone | Delivers | ACs | Files or modules | Test that proves it | Depends on | Status |
|---|---|---|---|---|---|---|---|
| 1 | M1 | R environment with all five packages, after the maintainer approves the download; settle the bootstrap reference | risk | `tests/benchmarks/generate_reference.R` (skeleton) | Version listing in the work folder | - | [ ] |
| 2 | M1 | Data, reference and test for two-way FE coefficients and SEs (D1, D4 with cohort effects) | AC1-AC3, AC5 | `tests/benchmarks/` | `test_parity.py` | 1 | [ ] |
| 3 | M2 | Both bootstrap p-values, nested and crossed (D2, D3) | AC4 | `tests/benchmarks/` | `test_parity.py` | 2 | [ ] |
| 4 | M2 | IV and pre-trend Wald (D8, D9) | AC1, AC5 | `tests/benchmarks/` | `test_parity.py` | 2 | [ ] |
| 5 | M2 | Entropy balancing, matching, Heckman (D5 to D7) | AC1, AC3 | `tests/benchmarks/` | `test_parity.py` | 1 | [ ] |
| 6 | M3 | Three pitfall examples | AC6-AC8 | `tests/test_pitfalls.py` | the same | - | [ ] |
| 7 | M3 | README table and validation notes; development record entry | AC9 | `README.md`, `docs/DEVELOPMENT_RECORD.md`, a README test | Table test | 2-6 | [ ] |

M1: one estimator compared end to end. M2: all of them. M3: examples and documentation.

## 5. Risk Register

| ID | Risk | Likelihood | Impact | Early warning sign | Mitigation | Owner lens |
|---|---|---|---|---|---|---|
| K1 | No installable wild-bootstrap reference | Medium | High | Slice 1 | Fallbacks in SPEC.md | Test |
| K2 | A comparison shows a real defect | Medium | High | Slice 2 or 3 | Record; fix in a T2 item that states the number changes (INV7) | Domain |
| K3 | Tolerances loosened until tests pass | Low | High | A tolerance with no measured value | AC3; code review | Test |

## 7. Definition of Done

`unit` and `independence` gates green, CI green on the same commit, AC1 to AC9 demonstrated, one fresh code review with no
open Blocker or Major.

## 9. Open Questions and Assumptions

See SPEC.md. Spec and plan approved by the maintainer on 2026-12-16. The download approval blocks slice 1. Slice 6 can be built without it.
