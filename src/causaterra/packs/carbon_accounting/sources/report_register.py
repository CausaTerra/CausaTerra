"""
causaterra.packs.carbon_accounting.sources.report_register
Where each report PDF read by `report_pdfs` came from.

`stage_report_pdf` copies a PDF you already have into `raw/report_pdfs/<unit>_<year>.pdf` and records its source URL, date,
SHA-256 and licence note in `raw/report_pdfs/register.csv`. PDFs placed there by hand are listed too, marked `no_provenance`
until a row is added. `report_pdf_register` writes `report_pdf_register.parquet`, one row per PDF or register row, with `status`:

- `ok`: the file has a register row with a source URL, and its hash matches (or none was recorded)
- `no_provenance`: no register row, or the row has no source URL
- `changed`: the file's hash differs from the one recorded
- `missing_file`: a register row whose file is not there
- `not_pdf`: the file does not start like a PDF

Nothing here downloads anything.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import shutil
from pathlib import Path

import pandas as pd

from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source

PDF_DIR = "report_pdfs"  # the folder `report_pdfs` reads
REGISTER = "register.csv"
REGISTER_COLUMNS = ["file", "source_url", "retrieved_on", "sha256", "licence_note"]
OUTPUT_COLUMNS = ["file", "unit_id", "year", "status", "sha256", "bytes", "source_url", "retrieved_on", "licence_note"]
_NAME = re.compile(r"^([A-Za-z0-9._-]+)_(\d{4})\.pdf$", re.I)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def is_pdf(path: Path) -> bool:
    with open(path, "rb") as f:
        return b"%PDF-" in f.read(1024)


def read_register(folder: Path) -> pd.DataFrame:
    p = folder / REGISTER
    if not p.exists():
        return pd.DataFrame(columns=REGISTER_COLUMNS)
    reg = pd.read_csv(p, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    if "file" not in reg.columns:
        raise ValueError(f"{p}: the register needs a 'file' column")
    return reg.reindex(columns=REGISTER_COLUMNS, fill_value="").drop_duplicates("file", keep="last").reset_index(drop=True)


def _write_register(folder: Path, reg: pd.DataFrame) -> None:
    tmp = folder / (REGISTER + ".part")
    reg.sort_values("file").to_csv(tmp, index=False, encoding="utf-8")
    tmp.replace(folder / REGISTER)


def stage_report_pdf(home: DataHome, path: str | Path, unit_id: str, year: int, source_url: str, *, retrieved_on: str | None = None,
                     licence_note: str = "", overwrite: bool = False) -> Path:
    """Copy a local report PDF into the `report_pdfs` folder under `<unit>_<year>.pdf` and record where it came from."""
    src = Path(path)
    name = f"{unit_id}_{int(year)}.pdf"
    if not _NAME.match(name):
        raise ValueError(f"unit_id may use letters, digits, '.', '_' and '-' only, and year needs four digits: {name!r}")
    if not re.match(r"^https?://\S+$", source_url or ""):
        raise ValueError("source_url must be the http(s) address the PDF was published at")
    if not src.is_file() or not is_pdf(src):
        raise ValueError(f"{src} is not a PDF file")
    folder = home.raw(PDF_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / name
    digest = sha256_of(src)
    if dest.exists() and sha256_of(dest) != digest and not overwrite:
        raise FileExistsError(f"{dest.name} already holds a different file; pass overwrite=True to replace it")
    if src.resolve() != dest.resolve():
        tmp = folder / (name + ".part")
        shutil.copyfile(src, tmp)
        tmp.replace(dest)
    reg = read_register(folder)
    row = pd.DataFrame([{"file": name, "source_url": source_url, "retrieved_on": retrieved_on or dt.date.today().isoformat(), "sha256": digest, "licence_note": licence_note}])
    _write_register(folder, pd.concat([reg[reg.file != name], row], ignore_index=True))
    return dest


@register_source
class ReportPDFRegister(Source):
    name = "report_pdf_register"
    provider = "Provenance register of the report PDFs placed in the report_pdfs folder"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "Register of addresses and file hashes; the PDFs themselves belong to their publishers"
    redistribution = "open"
    tier = "bulk"  # reads one local folder: no universe needed
    outputs = ("report_pdf_register.parquet",)

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        folder = home.raw(PDF_DIR)
        files = sorted(folder.glob("*.pdf"))
        if not files and not (folder / REGISTER).exists():
            raise SourceUnavailable(f"{self.name}: no PDFs or {REGISTER} in {folder}")
        return files

    def build(self, home: DataHome) -> list[Path]:
        folder = home.raw(PDF_DIR)
        files = {p.name: p for p in self.fetch(home)}
        reg = {r["file"]: r for r in read_register(folder).to_dict("records")}
        rows = []
        for name in sorted(set(files) | set(reg)):
            entry, path = reg.get(name, {}), files.get(name)
            m = _NAME.match(name)
            row = {"file": name, "unit_id": m.group(1) if m else None, "year": int(m.group(2)) if m else None,
                   **{k: entry.get(k) or None for k in ("source_url", "retrieved_on", "licence_note")}}
            if path is None:
                row.update(status="missing_file", sha256=entry.get("sha256") or None, bytes=None)
            else:
                digest = sha256_of(path)
                if not is_pdf(path):
                    status = "not_pdf"
                elif entry.get("sha256") and entry["sha256"].lower() != digest:
                    status = "changed"
                else:
                    status = "ok" if entry.get("source_url") else "no_provenance"
                row.update(status=status, sha256=digest, bytes=path.stat().st_size)
            rows.append(row)
        out = pd.DataFrame(rows, columns=OUTPUT_COLUMNS).astype({"year": "Int64", "bytes": "Int64"})
        return [write_table_file(out, home.processed / self.outputs[0])]


__all__ = ["ReportPDFRegister", "read_register", "sha256_of", "stage_report_pdf"]
