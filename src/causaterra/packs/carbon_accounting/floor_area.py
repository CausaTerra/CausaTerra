"""
causaterra.packs.carbon_accounting.floor_area
REIT floor area (m2) read from report files a study has staged (PDF annual reports, ESEF packages), named `<ticker>_<year>.pdf`
or `<ticker>_<year>.zip`. The output has the shape the panel recipe reads: `ticker, year, reit_floor_area_m2, source`.

The text rule is SP10's: a phrase such as "gross leasable area", "floor area", "GLA" or "NLA", then a number and a unit (m2,
sqm; sq ft is converted). Two changes, both from what SP10's own run showed: every match is tried, not only the first, and a
number that is a size threshold ("GLA > 10,000 sqm", "over", "at least", "minimum", "below") is skipped. SP10's only two rows
(URW 2024 and 2025, both exactly 10,000 m2) came from such a threshold in a footnote, not from a floor area.

This is a text heuristic: the first plausible figure near the phrase can still be a segment or a single-asset figure. Rows are
therefore candidates; `source` names the file so each can be checked against the report. Nothing is filled in for a report
without a match.
"""

from __future__ import annotations

import html
import re
import zipfile
from collections.abc import Iterable
from pathlib import Path

import pandas as pd

PHRASE = r"(?:gross\s+leasable\s+area|floor\s+area|total\s+area|gla|nla)"
M2 = re.compile(PHRASE + r"[^0-9]{0,40}([\d,]+(?:\.\d+)?)\s*(million\s*)?(?:m2|m²|sq\.?\s*m|sqm)", re.I)
SQFT = re.compile(PHRASE + r"[^0-9]{0,40}([\d,]+(?:\.\d+)?)\s*(million\s*)?(?:sq\.?\s*ft|sqft)", re.I)
THRESHOLD = re.compile(r"(?:>|<|≥|≤|&gt;|&lt;|above|over|under|below|exceed\w*|at\s+least|minimum|more\s+than|less\s+than|up\s+to)\s*[^0-9]{0,6}$", re.I)
FILENAME = re.compile(r"^([A-Za-z0-9._-]+)_(\d{4})")
SQFT_TO_M2 = 0.092903
MIN_M2 = 1_000
COLUMNS = ["ticker", "year", "reit_floor_area_m2", "source"]


def extract_floor_area_m2(text: str, *, min_m2: float = MIN_M2) -> float | None:
    """The first floor-area figure in `text` in m2, or None. Thresholds and figures under `min_m2` are skipped."""
    t = re.sub(r"\s+", " ", html.unescape(text))
    t = t.replace("&gt;", ">").replace("&lt;", "<")
    for pattern, mult in ((M2, 1.0), (SQFT, SQFT_TO_M2)):
        for m in pattern.finditer(t):
            before = t[max(0, m.start(1) - 24):m.start(1)]
            if THRESHOLD.search(before):
                continue
            val = float(m.group(1).replace(",", "")) * (1e6 if m.group(2) else 1.0) * mult
            if val >= min_m2:
                return val
    return None


def _candidates(directory: Path, pattern: str, tickers: set[str]) -> Iterable[tuple[str, int, Path]]:
    for path in sorted(directory.glob(pattern)) if directory.exists() else []:
        m = FILENAME.match(path.stem)
        if m and m.group(1) in tickers:
            yield m.group(1), int(m.group(2)), path


def reit_floor_area(
    tickers: Iterable[str], *, pdf_dir: Path | None = None, esef_dir: Path | None = None, max_pages: int = 60,
) -> pd.DataFrame:
    """One row per ticker and year with a figure; a PDF is read for its first `max_pages` pages. PDFs and packages that cannot
    be read are skipped (the count is in `df.attrs["unreadable"]`)."""
    wanted = set(tickers)
    rows, unreadable = [], 0
    if pdf_dir is not None:
        from pypdf import PdfReader

        for tk, yr, path in _candidates(Path(pdf_dir), "*.pdf", wanted):
            try:
                for page in PdfReader(str(path)).pages[:max_pages]:
                    txt = page.extract_text() or ""
                    if any(k in txt.lower() for k in ("floor area", "leasable area", "epra", "gla", "sqm", "m²")):
                        v = extract_floor_area_m2(txt)
                        if v:
                            rows.append({"ticker": tk, "year": yr, "reit_floor_area_m2": v, "source": f"PDF:{path.name}"})
                            break
            except Exception:  # noqa: BLE001 - a damaged report must not stop the rest
                unreadable += 1
    if esef_dir is not None:
        for tk, yr, path in _candidates(Path(esef_dir), "*.zip", wanted):
            try:
                with zipfile.ZipFile(path) as zf:
                    for member in zf.namelist():
                        if member.lower().endswith((".xhtml", ".html")):
                            v = extract_floor_area_m2(re.sub(r"<[^>]+>", " ", zf.read(member).decode("utf-8", "ignore")))
                            if v:
                                rows.append({"ticker": tk, "year": yr, "reit_floor_area_m2": v, "source": f"ESEF:{path.name}"})
                                break
            except Exception:  # noqa: BLE001
                unreadable += 1
    out = pd.DataFrame(rows, columns=COLUMNS).drop_duplicates(["ticker", "year"]).reset_index(drop=True)
    out.attrs["unreadable"] = unreadable
    return out


__all__ = ["extract_floor_area_m2", "reit_floor_area"]
