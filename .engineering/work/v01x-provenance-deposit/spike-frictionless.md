# Slice 1 spike: `frictionless`

Date: 2026-12-16. Question: can `frictionless` check the descriptor that AC8 and AC9 need? Answer: **yes, with two rules for
slice 7**. No package code was kept; the probe scripts were throwaway.

## Set-up

| | Python 3.11.18 | Python 3.12.16 |
|---|---|---|
| `frictionless[parquet]` | 5.21.0 installs | 5.21.0 installs |
| pandas / pyarrow | 3.1.2 / 26.0.1 | 3.1.2 / 26.0.1 |

Throwaway environments on Windows. In 5.21.0 the `parquet` extra adds only `pyarrow`, which CausaTerra already needs. Network
connections were blocked during every validation and none was attempted. Results were the same on both versions.

Each case wrote a small panel with pandas, as CSV and as Parquet, beside a descriptor that declares
`$schema: https://datapackage.org/profiles/2.0/datapackage.json`, and ran `validate()`.

## Works in CSV and Parquet

- A valid panel passes. Identifier text with leading zeros passes as `string`.
- A duplicate unit and time key fails.
- Text in a number column (AC9) and a fraction in an integer column fail.
- A missing column, an extra column, columns in another order and a primary key naming no field fail.
- A malformed `sources` entry and an unknown field type fail.
- Nullable number and boolean columns with gaps, infinite values and categorical text pass.

## Rules slice 7 must follow

1. **`primaryKey` alone does not catch a missing key.** A null or empty unit value, or a null time value, passed in both
   formats. With `constraints: {required: true}` on each key field, all three fail. Set it on every primary key field.
2. **The date type must follow the values, not only the dtype.** pandas writes a timezone-naive datetime column whose
   values are all midnight to CSV as `2020-01-01`, which `datetime` rejects. Use `date` for such a column and `datetime`
   for any other (times of day, fractions of a second or a timezone). Both choices passed in both formats for the cases
   they are meant for. `string` fails on a Parquet datetime column.

## Limits

- A row whose cells are all empty is reported as `blank-row`. A panel with a primary key cannot have one; a panel
  without one could, and would fail validation.
- The library accepted the version 2 `$schema` line. Whether it applies the whole version 2 profile was not checked.
- Not run: Ubuntu, pandas 2.x, and large or nested columns. CI covers Ubuntu when slice 7 lands.

## For slice 7

Add `frictionless[parquet]>=5.21,<6` to the `dev` extra. Risk K3 did not occur; the JSON-schema fallback is not needed.
