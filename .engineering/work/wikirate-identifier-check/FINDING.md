# WikiRate company identifiers: can they attach data to the wrong firm?

Date: 2026-12-16. Read only: no product code changed, nothing committed, no network requests.
Reproduce: `.venv\Scripts\python.exe .engineering\work\wikirate-identifier-check\repro.py data`

## Verdict

- **No panel built by CausaTerra can take this error today.** No code in the package joins WikiRate companies to a study
  universe.
- **The stored table is wrong for some firms, and any identifier join made on it will attach data to the wrong firm.**
  It is not only ISIN: **LEI and SEC CIK are wrong too**.
- Severity: latent. Under the Data lens ("a value can reach output with the wrong firm") it must be closed before a
  WikiRate linker is written, and users who join the table themselves should be told now.

## How a universe could reach WikiRate companies (traced)

| Path | What it does with WikiRate identifiers |
|---|---|
| `warehouse/wikirate.py` | `parse_identifiers` copies LEI, ISIN, CIK as WikiRate holds them into `wikirate_companies.parquet`. No validation, no conflict flag. It takes no universe. ISINs are one `\|`-joined string. |
| `warehouse/spine.py` | GLEIF (by universe LEI or exact name) and OpenFIGI (by universe ISIN or ticker). Neither reads WikiRate. `upsert_firms` is never given WikiRate values. |
| `core/keys.py` | Defines `firms.isin`/`lei`/`cik` and `EntityCrosswalk`. Nothing builds a link to a WikiRate `company_id`. |
| `packs/carbon_accounting/assemble.py` | Reads fixed file names, the universe and overlays merged on `(unit, year)`. It does not read the WikiRate tables. |
| `packs/carbon_accounting/open_answers.py` | Filters answers by licence only. |

The risk is a join written outside the package (or a future linker). The docstring of `parse_identifiers` calls these
"the identifier columns the spine uses", which invites that join, though the spine does not use them.

## Reproduction

A universe row for Ford Motor Company, joined to the stored tables by identifier:

| Identifier | Records hit | Answers | Result |
|---|---|---|---|
| ISIN `US3453708600` | Formosa Chemicals & Fibre Corporation only | 7 | **Every value is the wrong firm; Ford's 100 answers are missed** |
| LEI `20S05OYHG0MQM4VUIC57` | Ford and Formosa Chemicals | 107 | 7 wrong-firm answers mixed in |
| CIK `0000037996` | Ford and Formosa Chemicals | 107 | the same |

The ISIN case shows that a "link only when exactly one record holds the identifier" rule (as used for SimFin) does **not**
protect: the Ford record holds no ISIN, so the wrong record is the unique match.

## How many companies

17,815 records, 2,857 with an ISIN. The exact number that are wrong **cannot be determined offline**: there is no
independent ISIN-to-name table for most countries.

**At least 13 records hold another legal entity's ISIN** (about 230 answers):

| Evidence | Records |
|---|---|
| Same LEI as another firm's record (Formosa also the same CIK) | Formosa Chemicals (Ford's ISINs); KLA Corporation (Japanese ISINs; its LEI is also on Kobe Steel) |
| Korean ISIN against the OpenDART corporation list | Hesteel (Husteel); Daishi Hokuetsu (DL Holdings); Lonza (Lotte Chemical); Korea Gas (Korea Investment Holdings); Mirae Asset Financial Group (Mirae Asset Life, a group company); Amorepacific Corporation (Amorepacific Holdings, its parent) |
| Same ISINs on records of different firms | Ericsson (Equinor's whole list); Motorola Solutions (Mowi's); DLG Group (Direct Line's); Experian or Entain; Olvi or Digia |

Which firm owns an ISIN was judged by reading names; for the middle row it rests on the DART list, elsewhere partly on
general knowledge (for example that the Japanese ISINs under KLA are Kobe Steel's).

Wider signals (these are **not** error counts):

- Korea is the one country checked against a registry: of 53 resolved (record, stock code) pairs, 6 point to a different
  entity, 1 is unclear ("Samsung" holding Samsung Electronics) and 46 are the same company (some renamed). This suggests
  the true total is well above 13, but one country is not a sample of the table.
- 40 groups (82 records) share an ISIN and 38 groups (77 records) share an LEI. Most are one firm listed twice or
  renamed. A few are different firms.
- 295 of 2,785 records with a headquarters country have no ISIN with that country's prefix. Most are US listings,
  Eurobonds or offshore incorporation; 71 remain after setting those aside, and that list mixes legitimate cases with
  likely errors.
- 473 records have an ISIN and no LEI, so for them ISIN is the only global identifier.
- 3 records hold values that are not even ISIN-shaped.

The cause is unknown (entry by WikiRate users or an import on their side are both possible). The flattening code copies
what the API returns; the raw company cache was not compared record by record.

## Fix direction

1. **Never link on one WikiRate identifier.** A future linker should need an identifier **and** an exact normalised name
   (`spine.normalize_name`), and leave the firm unlinked when they disagree or when any of LEI, CIK or ISIN is also held by
   a differently named record (INV6: in conflict stays missing). This fails closed on renames; a study can confirm those
   in its own reviewed crosswalk (`firm_id` to WikiRate `company_id`).
2. **Flag in `build`, do not delete or repair.** Add a column saying which identifiers are shared between records. This
   catches Ford/Formosa but **not** Daishi/DL, whose ISIN sits on one record only, so it supports rule 1 and does not
   replace it.
3. **Say so now** in the `wikirate.py` docstring, the README source row and its limits list: WikiRate identifiers are
   crowd-sourced, contain other firms' LEI, ISIN and CIK, and are not safe to join on alone. Correct the
   `parse_identifiers` docstring.
4. Optional, needs a terms check first: verify LEI names through `gleif_lei`, and ISIN against an authoritative
   ISIN-to-LEI mapping.
5. Tests: a synthetic pair reproducing the Ford case (ISIN on the wrong record only) and the shared-LEI case.
6. Reporting the errors to WikiRate is the maintainer's decision.

## Not checked

- ISIN ownership outside Korea, apart from records that share an identifier. No ISIN check digits counted here.
- LEI or CIK errors on records that do not share the value with another record; no GLEIF or SEC lookup was made.
- `wikidata` and `open_corporates_id`: shared values were counted (32 and 31) but the groups were not read.
- Whether the **answers** under a wrong record belong to the named company or to the identifier's owner.
- Whether the errors are still on the live WikiRate site (stored data only), and the raw cache against the built table.
- Join code in study folders or anywhere outside this repository's `src/`.
- The Net Zero Tracker comparison that first showed the errors was not repeated.
