"""
Offline, read-only check of the identifiers in the stored `wikirate_companies` table.

    python .engineering/work/wikirate-identifier-check/repro.py [data-home]     # default: data

Needs `processed/wikirate_companies.parquet`, `processed/wikirate_answers.parquet` and, for the Korean check,
`processed/kr_dart_corporations.parquet`. Writes nothing.
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pandas as pd

from causaterra.warehouse.spine import normalize_name
from causaterra.warehouse.wikidata import clean_isin

home = Path(sys.argv[1] if len(sys.argv) > 1 else "data") / "processed"
companies = pd.read_parquet(home / "wikirate_companies.parquet").set_index("company_id")
answers = pd.read_parquet(home / "wikirate_answers.parquet")
# One row per (company, ISIN). Only the columns needed: some records hold thousands of ISINs.
isins = companies["isin"].dropna().str.split("|").explode().rename("isin").reset_index()


def label(cid: int) -> str:
    r = companies.loc[cid]
    return f"{r['name']} [{r['hq_country_iso2']}] (id {cid})"


print("== 1. A plain identifier join for one firm (universe row: Ford Motor Company) ==")
for column, value in (("isin", "US3453708600"), ("lei", "20S05OYHG0MQM4VUIC57"), ("cik", "0000037996")):
    if column == "isin":
        hits = sorted(set(isins.loc[isins["isin"] == value, "company_id"]))
    else:
        hits = sorted(companies.index[companies[column] == value])
    n = int(answers["company_id"].isin(hits).sum())
    print(f"  {column}={value}: {len(hits)} record(s), {n} answers -> " + "; ".join(label(c) for c in hits))

print("\n== 2. Size of the table ==")
print(f"  records {len(companies)}; with an ISIN {isins['company_id'].nunique()}; (record, ISIN) pairs {len(isins)}")
print(f"  with an ISIN and no LEI: {int((companies['isin'].notna() & companies['lei'].isna()).sum())}")
bad = isins[isins["isin"].map(clean_isin).isna()]
print(f"  values that are not ISIN-shaped: {len(bad)} on {bad['company_id'].nunique()} records (shape only, no check digit)")

print("\n== 3. Identifiers held by more than one record ==")
for column in ("isin", "lei", "cik"):
    table = isins if column == "isin" else companies[column].dropna().reset_index()
    holders = table.groupby(column)["company_id"].apply(lambda s: tuple(sorted(set(s))))
    shared = holders[holders.map(len) > 1]
    groups = sorted(set(shared))
    ids = {c for g in groups for c in g}
    print(f"  {column}: {len(shared)} values, {len(groups)} groups, {len(ids)} records, {int(answers['company_id'].isin(ids).sum())} answers")
    for g in groups:
        if len({normalize_name(companies.at[c, "name"]) for c in g}) > 1:
            print("      " + " || ".join(label(c) for c in g))

print("\n== 4. Korean ISINs against the OpenDART corporation list (KR7 + 6-digit stock code) ==")
dart = pd.read_parquet(home / "kr_dart_corporations.parquet").dropna(subset=["stock_code"])
by_code = dart.groupby("stock_code")["corp_eng_name"].apply(list).to_dict()
kr = isins[isins["isin"].str.startswith("KR7")].copy()
kr["code"] = kr["isin"].str[3:9]
kr = kr.drop_duplicates(["company_id", "code"])
status = Counter()
for r in kr.itertuples():
    names = by_code.get(r.code)
    if not names:
        status["stock code not listed"] += 1
    elif normalize_name(companies.at[r.company_id, "name"]) in {normalize_name(n) for n in names}:
        status["same name"] += 1
    else:
        status["different name (read by hand)"] += 1
        print(f"      {label(r.company_id)} {r.isin} -> {names[0]}")
print(f"  {len(kr)} (record, stock code) pairs: {dict(status)}")

print("\n== 5. Headquarters known, but no ISIN with that country's prefix (candidates, not errors) ==")
prefixes = isins.assign(prefix=isins["isin"].str[:2]).groupby("company_id")["prefix"].agg(set)
hq = companies.loc[prefixes.index, "hq_country_iso2"]
odd = [c for c in prefixes.index if pd.notna(hq[c]) and hq[c] not in prefixes[c]]
usual = {"US", "XS", "KY", "BM", "JE", "GG", "VG", "IM"}
rest = [c for c in odd if not prefixes[c] <= usual]
print(f"  {len(odd)} of {int(hq.notna().sum())} records; {len(rest)} left after setting aside US, XS and offshore-only")
