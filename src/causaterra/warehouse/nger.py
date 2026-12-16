"""
causaterra.warehouse.nger
`au_nger_registered_corporations` (`tier="bulk"`, `redistribution="open"`): the Clean Energy Regulator's annual
"Greenhouse and energy information by registered corporation" (National Greenhouse and Energy Reporting scheme): for each
corporation above the publication threshold, total Scope 1 and Scope 2 emissions (tCO2-e) and net energy consumed (GJ), by
financial year (`2024-25` is fiscal year 2025).

Terms (cer.gov.au, "Use of our content", read 2026-12-16): most content is CC BY 4.0 unless marked otherwise; attribute it as
"Licensed from the Clean Energy Regulator, Commonwealth of Australia under a Creative Commons Attribution 4.0 licence." (as
supplied) or "Based on Clean Energy Regulator material licensed under a Creative Commons Attribution 4.0 licence." (changed).
The older releases on data.gov.au (2008-09 to 2014-15) are listed as CC BY 3.0 AU; this source reads 2018-19 onwards.

The documents are public files at `cer.gov.au/document/greenhouse-and-energy-information-registered-corporation-<period>`; each
period exists as a CSV and as a spreadsheet (suffix `-0` or none, in either order), and the first one that parses is used. A
period that is not published yet (HTTP 404) is skipped; any other error stops the run, with the periods already saved kept.
A saved period is not downloaded again unless `refresh`.

All corporations are kept, with their ABN (`Identifying details`). Linking corporations to firms is a separate step:
`causaterra.packs.carbon_accounting.nger_link.link_nger_firms`.
"""

from __future__ import annotations

import io
import re
import urllib.error
from datetime import date
from pathlib import Path

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited

BASE = "https://cer.gov.au/document/greenhouse-and-energy-information-registered-corporation-"
FIRST_FISCAL_YEAR = 2019  # the 2018-19 reporting year
SUFFIXES = ("-0", "")
COLUMNS = ["fiscal_year", "period", "organisation", "abn", "scope1_tco2e", "scope2_tco2e", "energy_gj", "notes"]


def period_label(fiscal_year: int) -> str:
    return f"{fiscal_year - 1}-{str(fiscal_year)[2:]}"


def _num(v: object) -> float | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = re.sub(r"[^\d.\-]", "", str(v).replace(",", ""))
    try:
        return float(s) if s not in ("", "-", ".") else None
    except ValueError:
        return None


def parse_nger(content: bytes, fiscal_year: int) -> pd.DataFrame:
    """One period's rows. The columns are found by name (organisation, scope 1, scope 2, energy in GJ); `None` when not parseable."""
    head = content[:4]
    if head[:2] == b"PK":
        # the spreadsheets open with a few rows of notes; the header is the row that has "Organisation name"
        raw = pd.read_excel(io.BytesIO(content), header=None, dtype=object)
        hdr = next((i for i in range(min(len(raw), 30)) if raw.iloc[i].astype(str).str.strip().str.lower().eq("organisation name").any()), None)
        if hdr is None:
            raise ValueError("no header row with 'Organisation name'")
        df = raw.iloc[hdr + 1:].copy()
        df.columns = [str(c).strip() for c in raw.iloc[hdr]]
        df = df.reset_index(drop=True)
    elif head.lstrip()[:1] == b"<":
        raise ValueError("html, not data")
    else:
        df = pd.read_csv(io.BytesIO(content), encoding="cp1252")
        if not any("organisation" in str(c).lower() for c in df.columns):
            raise ValueError("no 'Organisation name' column")
    cols = {str(c).lower(): c for c in df.columns}
    org = next((c for k, c in cols.items() if "organisation" in k or "corporation" in k), df.columns[0])
    s1 = next((c for k, c in cols.items() if "scope 1" in k), None)
    s2 = next((c for k, c in cols.items() if "scope 2" in k), None)
    en = next((c for k, c in cols.items() if "energy" in k and "gj" in k), None)
    abn = next((c for k, c in cols.items() if "identifying" in k or "abn" in k), None)
    notes = next((c for k, c in cols.items() if "note" in k), None)
    out = pd.DataFrame({
        "fiscal_year": fiscal_year, "period": period_label(fiscal_year),
        "organisation": df[org].astype(str).str.strip(),
        "abn": df[abn].astype(str).str.replace(r"\D", "", regex=True) if abn else None,
        "scope1_tco2e": df[s1].map(_num) if s1 else None, "scope2_tco2e": df[s2].map(_num) if s2 else None,
        "energy_gj": df[en].map(_num) if en else None, "notes": df[notes].astype(str) if notes else None,
    })
    return out[out["organisation"].ne("") & out["organisation"].ne("nan")].reset_index(drop=True)


@register_source
class NGERRegisteredCorporations(_RateLimited):
    name = "au_nger_registered_corporations"
    provider = "Clean Energy Regulator, Commonwealth of Australia (NGER scheme)"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "CC BY 4.0 (cer.gov.au 'Use of our content', read 2026-12-16)"
    attribution = "Licensed from the Clean Energy Regulator, Commonwealth of Australia under a Creative Commons Attribution 4.0 licence."
    redistribution = "open"
    tier = "bulk"
    outputs = ("au_nger_corporations.parquet",)
    min_interval = 0.5

    def _saved(self, home: DataHome, fy: int) -> Path | None:
        raw = home.raw(self.name)
        found = sorted(raw.glob(f"{period_label(fy)}.*")) if raw.exists() else []
        return found[0] if found else None

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        raw = home.raw(self.name)
        written: list[Path] = []
        for fy in range(FIRST_FISCAL_YEAR, date.today().year + 2):
            have = self._saved(home, fy)
            if have and not refresh:
                written.append(have)
                continue
            got = None
            for suf in SUFFIXES:
                self._throttle()
                try:
                    body = http.get_bytes(f"{BASE}{period_label(fy)}{suf}", timeout=60)
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:
                        continue  # not published (yet) under this name
                    raise SourceUnavailable(f"{self.name}: HTTP {exc.code} for {period_label(fy)}; stopped, {len(written)} periods saved; re-run to resume") from None
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}) for {period_label(fy)}; stopped, {len(written)} periods saved; re-run to resume") from None
                try:
                    parse_nger(body, fy)
                except Exception:
                    continue  # not a data file (e.g. a web page): try the other name
                got = (suf, body)
                break
            if got is None:
                continue
            ext = "xlsx" if got[1][:2] == b"PK" else "csv"
            raw.mkdir(parents=True, exist_ok=True)
            path = raw / f"{period_label(fy)}.{ext}"
            tmp = path.with_name(path.name + ".part")
            tmp.write_bytes(got[1])
            tmp.replace(path)
            written.append(path)
        if not written:
            raise SourceUnavailable(f"{self.name}: no period could be fetched; check the connection or whether cer.gov.au moved the documents")
        return written

    def build(self, home: DataHome) -> list[Path]:
        frames = []
        for fy in range(FIRST_FISCAL_YEAR, date.today().year + 2):
            p = self._saved(home, fy)
            if p is not None:
                frames.append(parse_nger(p.read_bytes(), fy))
        if not frames:
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({home.raw(self.name)}); fetch first")
        return [write_table_file(pd.concat(frames, ignore_index=True)[COLUMNS], home.processed / self.outputs[0])]


__all__ = ["NGERRegisteredCorporations", "parse_nger", "period_label"]
