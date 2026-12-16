# Release check: v0.1.1 (portable provenance, re-run, deposit description, unit guard)

Date: 2026-12-16. Tier: T2. Branch: `release-v0.1.1` off `main` (`cec9784`).

## Verdict: NO-GO for tagging `v0.1.1` yet

Ready to commit, push, and open a PR into `main`. Tagging `v0.1.1` remains **NO-GO** until:
1. This `0.1.1` version-bump commit merges to `main` and passes CI on `main` (Ubuntu and Windows, Python 3.11 and 3.12).
2. Maintainer accepts/overrides the two `[ASSUMPTION]` items in [SPEC.md](SPEC.md) and the unrehearsed PyPI rollback procedure.

| Check | Result |
|---|---|
| Gates at T2 | Pass on this tree (`unit`, `independence` in `evidence.json`) |
| CI on `release-v0.1.1` | **Not run yet** (uncommitted; prior `cec9784` / PR #12 passed all 4 CI jobs) |
| Every AC demonstrated | **Pass:** [VALIDATION.md](VALIDATION.md) demonstrates `AC1`–`AC18` (happy and unhappy paths) and the safe local Quickstart commands; `R13` (`carbon_accounting` has no file-name option in `DEFAULTS`) tested via custom preset |
| Independent review | **Pass:** [code3.md](reviews/code3.md) is **Approve** (0 Blocker, 0 Major, 0 Minor, 1 pre-existing Note `R13`; verifies R4, R9, R12 from `82c5278`) |
| Adversarial test | **Pass:** [code1.md](reviews/code1.md) red-team suite (`code1_attack.py` / `code1_probes.py`), plus groups `E`/`F` and targeted R4/R9/R12 probes in [code3.md](reviews/code3.md); Linux, `pandas 2`, and OS file symlinks on Windows not exercised locally |
| Open markers | **Override needed:** two `[ASSUMPTION]` lines in [SPEC.md](SPEC.md) (adapter studies are not re-run in `0.1.1`; joint-outcome units wait for `v0.2.0`) |
| Secrets and debris | **Pass:** no secrets or `.env` files in diff; `independence` gate (`notes/forbidden_terms.txt`) passed |
| Data and contracts | **Pass:** manifest moves to schema `1.1`; `causaterra-verify` still reads `0.1.0` manifests; newly refused inputs/names are documented |
| Rollback | **Written, not rehearsed against PyPI:** pre-release revert is standard git revert; post-release PyPI yank + `0.1.2` cannot be rehearsed before publishing |
| README | **Pass:** updated to `0.1.1`, includes WikiRate identifier warning and `verify` limits/refusals |
| Version | **Pass:** raised to `0.1.1` in `pyproject.toml`, `src/causaterra/__init__.py`, `src/causaterra/core/manifest.py`, `CITATION.cff`, and `README.md` |

## Summary for users

- Provenance files (`run_manifest.json`, `<panel>.provenance.json`, `<panel>.public_deposit.json`) hold no local paths, so a copied study folder verifies anywhere.
- `causaterra-verify --rerun` recomputes CSV tables from the recorded spec and panel and compares them against golden tolerances.
- Public deposits emit `<stem>_public.datapackage.json` (Frictionless Data Package v2).
- `rollup_panel` and `convert_units` guard against mixing or converting incompatible declared units.
- `README.md` and `warehouse/wikirate.py` warn that crowd-sourced WikiRate identifiers (LEI, ISIN, CIK) can belong to another firm and must not be joined on alone.
- **Breaking:** `causaterra-verify` refuses a missing or unknown `schema_version`, network/UNC/device paths, dot files, linked study folders, and manifests recording no table or artifact.

Known limits: `R13` (`Note` only); `--rerun` refuses adapter studies and in-memory panels; WikiRate identifiers in stored tables are unvalidated ([finding](../wikirate-identifier-check/FINDING.md)).

## PR description (for `release-v0.1.1` → `main`)

- **Why:** Prepare package metadata and release record for `v0.1.1`.
- **What:** Bump version from `0.1.0` to `0.1.1` in `pyproject.toml`, `src/causaterra/__init__.py`, `src/causaterra/core/manifest.py`, `CITATION.cff`, and `README.md`, and update `.engineering/work/v01x-provenance-deposit/RELEASE.md`.
- **How verified:** Refreshed local editable metadata (`0.1.1`), ran T2 quality gates (`unit` and `independence` PASS), building on [VALIDATION.md](VALIDATION.md) (`AC1`–`AC18`) and [code3.md](reviews/code3.md) (`Approve`).
- **Risk & Rollback:** Metadata/version bump only (no golden table or estimator change). Revert the merge commit before tagging if CI fails.

## Release and rollback runbook (PowerShell 5.1)

**Preconditions:** working tree clean on `release-v0.1.1`; `run_gates.py --check` prints `CURRENT: PASS`; `gh auth status` logged in; maintainer approves commit/PR/merge/tag.

1. Commit, push, and open PR for `release-v0.1.1` → `main`:
   - `git status --short` (expect clean after commit)
   - `gh pr create --base main --head release-v0.1.1 --title "Bump version to 0.1.1" ...`
   - **Stop condition:** any CI job fails on Ubuntu/Windows or Python 3.11/3.12 → do not merge; fix on branch or close PR.
2. Merge PR after all 4 CI checks pass, then verify `main` CI is green:
   - `gh pr merge <PR> --merge`
   - `git checkout main; git pull --ff-only origin main`
   - `gh run list --branch main -L 2` (expect `completed success` for the merge commit SHA)
   - **Stop condition:** `main` CI fails or `pyproject.toml` version != `0.1.1` → revert merge commit before tagging.
3. Cut GitHub release `v0.1.1` from the green `main` commit (starts `.github/workflows/publish.yml`):
   - `gh release create v0.1.1 --target main --title "v0.1.1" --notes-file ...`
   - Approve the `pypi` environment deployment in GitHub Actions when `publish.yml` pauses for approval.
   - **Stop condition:** `build` job fails `twine check --strict` or `pytest -q` → do not approve `pypi` deploy; delete draft/release and fix in `0.1.2` (or before publish).

**Rollback:**
- Before tag/publish: `git revert -m 1 <merge-sha>` on `main` (via PR).
- After PyPI publish (PyPI versions cannot be overwritten): yank `0.1.1` on PyPI (`pypi.org/manage/project/causaterra/release/0.1.1/`), fix on `main`, and release `0.1.2`. Zenodo version records remain archived.

## Post-release checks

- Watch `.github/workflows/publish.yml` to completion (within ~10 minutes of approving `pypi`), then run `pip index versions causaterra` / test install `0.1.1` in a clean virtual environment.
- Confirm Zenodo minted a new version DOI under concept DOI `10.5281/zenodo.25237748` within 30 minutes.
- **Rollback trigger:** install failure on Python 3.11/3.12 (`pip install causaterra==0.1.1`), missing CLI entry points, or broken import → yank `0.1.1` immediately and cut `0.1.2`.
- After a successful publish, update `README.md` with `pip install causaterra` if desired.
