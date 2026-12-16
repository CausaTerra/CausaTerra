# Release check: v0.1.1 (portable provenance, re-run, deposit description, unit guard)

Date: 2026-12-16. Tier T2. Base: `60027a1` on `main`, with the review fixes uncommitted.

## Verdict: NO-GO for release

The code can go to a branch and pull request, which is how CI gets run on it. It cannot be tagged `v0.1.1` yet.

| Check | Result |
|---|---|
| Gates at T2 | Pass on this tree (`unit`, `independence`), rerun after a late `wikirate.py` docstring edit had made the evidence stale |
| CI on these changes | **Fail: not run** (uncommitted). Ubuntu, Python 3.11 and the Windows file-link case are untested for the fixes |
| Every AC demonstrated | **Fail: no `VALIDATION.md`.** [Code review 2](reviews/code2.md) maps each AC to tests; AC13 `preset_options` is not exercised (R13) |
| Independent review | Pass: code review 2 is Approve with Minor, no Blocker or Major. Its R4, R9 and R12 fixes came afterwards and are **not independently reviewed** |
| Adversarial test | Pass: red team record in [code review 1](reviews/code1.md), run before the later fixes; Linux, pandas 2 and file links not attacked |
| Open markers | Two `[ASSUMPTION]` lines in SPEC.md (adapter studies are not re-run in 0.1.1; joint-outcome units wait for v0.2.0). Maintainer to accept |
| Secrets and debris | No match in the added lines; the new review and check scripts are not product code |
| Data and contracts | Manifest moves to `1.1`; `verify` still reads 0.1.0 manifests. `verify` now refuses cases it accepted before |
| Rollback | **Partly written, not rehearsed** (below) |
| README | **Incomplete:** no WikiRate identifier warning in the source row or limits list, though the module docstring has it |
| Version | Still `0.1.0`, on purpose: raise it last |

## To reach GO

1. Commit on a branch, open a pull request, get CI green (`release-captain`, on your word).
2. Add the WikiRate warning to the README (`build-engineer`).
3. Write `VALIDATION.md` (`verification-engineer`).
4. Review the R4, R9 and R12 fixes, or accept them as unreviewed (your call).
5. Raise the version to 0.1.1 last: `pyproject.toml`, `src/causaterra/__init__.py`, `CITATION.cff`, `README.md`; check what the `0.1.0` default in `core/manifest.py` is for.
6. Rerun the gates on the final commit.

## Summary for users

- Written provenance files hold no local paths, so a copied study folder verifies anywhere.
- `causaterra-verify --rerun` recomputes the CSV tables and compares them.
- Public extracts get a data package description.
- Roll-ups refuse to mix units.
- Breaking: `verify` refuses a missing or unknown `schema_version`, network paths, dot files, linked study folders and manifests that record no table or artifact.

Known limits: R13 open; WikiRate identifiers in the stored table can belong to another firm
([finding](../wikirate-identifier-check/FINDING.md)).

## Rollback

- Before release: revert the merge commit.
- After release: a PyPI version cannot be replaced. Yank `0.1.1` on PyPI, fix, and release `0.1.2`. The Zenodo version stays.
- A `1.1` manifest is not expected to verify under 0.1.0 (not tested).

## Publishing, once GO

A published GitHub release tagged `v0.1.1` starts `publish.yml`, which stops if the tag differs from `pyproject.toml`
and waits for approval in the `pypi` environment. Afterwards: add `pip install causaterra` to the README if the upload
worked, and check that Zenodo added a version under the same record.
