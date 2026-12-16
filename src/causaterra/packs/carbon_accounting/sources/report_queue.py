"""
causaterra.packs.carbon_accounting.sources.report_queue
A list of Australian and Hong Kong report PDFs for a person to download by hand.

The website terms of ASX and HKEX do not allow robots or scripts without written consent, so nothing here
requests either site, or any other: `report_download_queue` only reads the universe and the `report_pdfs` folder.

Universe: one row per firm-year, with `firm_id` or `ticker` ending `.AX` or `.HK` (a `ticker` column is read first),
`year` (the year the report covers, as used in `<unit>_<year>.pdf`), and optionally `name` / `company_hint` and `website`.
Other firms are left out.

`report_download_queue.csv` has one row per firm-year: the company's own website, the exchange page, the file name
`report_pdfs` expects, `status` (`staged`, `to_download`, or `bad_unit_id`), and two empty columns, `local_file` and
`source_url`. Copy the file elsewhere (a rebuild overwrites it), fill those two columns for each PDF downloaded, and
pass the copy to `stage_downloaded`, which records each one with `stage_report_pdf`.

Prefer the copy on the company's own website, under that site's terms. HKEX's terms also restrict where material
from its website may be stored and bar automated analysis of its text, which may cover parsing a PDF taken from it:
read them before running `report_pdfs` on such a file.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from causaterra.packs.carbon_accounting.sources.report_register import PDF_DIR, stage_report_pdf
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source

# ticker suffix -> (exchange, page for a person to open, "{code}" filled from the ticker)
EXCHANGES = {
    ".AX": ("ASX", "https://www.asx.com.au/markets/company/{code}"),
    ".HK": ("HKEX", "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=en"),
}
QUEUE_COLUMNS = ["unit_id", "year", "name", "exchange", "code", "status", "file_name", "company_website", "exchange_page", "local_file", "source_url"]
_UNIT = re.compile(r"^[A-Za-z0-9._-]+$")


def _cell(row: dict, *columns: str) -> str | None:
    for c in columns:
        v = row.get(c)
        if v is not None and not pd.isna(v) and str(v).strip():
            return str(v).strip()
    return None


@register_source
class ReportDownloadQueue(Source):
    name = "report_download_queue"
    provider = "The study universe: ASX and HKEX firm-years whose reports a person downloads by hand"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "List built from the study universe and public page addresses; no exchange content"
    redistribution = "open"
    tier = "scoped"
    outputs = ("report_download_queue.csv",)

    def build(self, home: DataHome) -> list[Path]:
        uni = self.target_universe(home)
        if uni is None or uni.empty or "year" not in uni.columns or not {"firm_id", "ticker"} & set(uni.columns):
            raise SourceUnavailable(f"{self.name}: pass --universe with firm_id (or ticker) and year columns, one row per firm-year")
        folder = home.raw(PDF_DIR)
        rows: dict[tuple[str, int], dict] = {}
        for r in uni.to_dict("records"):
            unit = _cell(r, "firm_id", "ticker")
            listed = next((t for c in ("ticker", "firm_id") if (t := (_cell(r, c) or "").upper())[-3:] in EXCHANGES), None)
            year = pd.to_numeric(r.get("year"), errors="coerce")
            if unit is None or listed is None or pd.isna(year):
                continue
            exchange, page = EXCHANGES[listed[-3:]]
            code, file_name = listed[:-3], f"{unit}_{int(year)}.pdf"
            status = "bad_unit_id" if not _UNIT.match(unit) else "staged" if (folder / file_name).exists() else "to_download"
            rows[unit, int(year)] = {
                "unit_id": unit, "year": int(year), "name": _cell(r, "name", "company_hint"), "exchange": exchange, "code": code,
                "status": status, "file_name": file_name, "company_website": _cell(r, "website"), "exchange_page": page.format(code=code),
                "local_file": "", "source_url": "",
            }
        if not rows:
            raise SourceUnavailable(f"{self.name}: no firm-year with a .AX or .HK ticker and a year in the universe")
        out = pd.DataFrame([rows[k] for k in sorted(rows)], columns=QUEUE_COLUMNS)
        return [write_table_file(out, home.processed / self.outputs[0])]


def stage_downloaded(home: DataHome, table: str | Path, *, licence_note: str = "", overwrite: bool = False) -> pd.DataFrame:
    """
    Record the PDFs listed in a filled-in copy of the queue. Rows without `local_file` are skipped. A relative
    `local_file` is read from the table's folder. Returns one row per attempted file with `result` (`staged` or the reason it was not).
    """
    table = Path(table)
    filled = pd.read_csv(table, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    missing = {"unit_id", "year", "local_file", "source_url"} - set(filled.columns)
    if missing:
        raise ValueError(f"{table}: missing column(s) {sorted(missing)}")
    results = []
    for r in filled.to_dict("records"):
        local = r["local_file"].strip().strip('"')  # Windows "Copy as path" adds quotes
        if not local:
            continue
        try:
            stage_report_pdf(home, table.parent / local, r["unit_id"].strip(), int(r["year"]), r["source_url"].strip(),
                             licence_note=licence_note, overwrite=overwrite)
            result = "staged"
        except (ValueError, OSError) as exc:
            result = str(exc)
        results.append({"unit_id": r["unit_id"], "year": r["year"], "local_file": local, "result": result})
    return pd.DataFrame(results, columns=["unit_id", "year", "local_file", "result"])


__all__ = ["ReportDownloadQueue", "stage_downloaded"]
