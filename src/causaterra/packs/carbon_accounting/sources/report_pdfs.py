"""
causaterra.packs.carbon_accounting.sources.report_pdfs
Scope 3 disclosures parsed from public corporate report PDFs: CDP Climate Change responses
(C6.5 / 7.8), ISSB/AASB S2, TCFD and CSRD sustainability reports.

PDFs are placed in `raw/report_pdfs/` as `<unit>_<year>.pdf` (by hand or by a report crawler).
`build` writes:

- `cdp_pdf_c65_extracted.csv`: one row per Scope 3 category (1-15), Scope 3 total (0) or
  Scope 1 total (-1) found, with evaluation status, tCO2e, methodology text, % primary data,
  spend-based share (base, lower and upper bound), and document-level assurance and
  physical-throughput signals
- `cdp_pdf_firm_year_summary.csv`: per unit-year-PDF category sum, emission-weighted
  spend-based share, Scope 1, assurance/throughput signals, and category attrition rate
  between consecutive years
"""

from __future__ import annotations

import logging
import math
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

from causaterra.warehouse.home import DataHome
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source

SCOPE3_CATEGORIES = [
    (1, "Purchased goods and services"),
    (2, "Capital goods"),
    (3, "Fuel-and-energy-related activities"),
    (4, "Upstream transportation and distribution"),
    (5, "Waste generated in operations"),
    (6, "Business travel"),
    (7, "Employee commuting"),
    (8, "Upstream leased assets"),
    (9, "Downstream transportation and distribution"),
    (10, "Processing of sold products"),
    (11, "Use of sold products"),
    (12, "End of life treatment of sold products"),
    (13, "Downstream leased assets"),
    (14, "Franchises"),
    (15, "Investments"),
]


def match_scope3_category(text: str) -> tuple[int, str] | None:
    tl = re.sub(r"[^a-z0-9 ]", " ", str(text).lower())
    for num, name in SCOPE3_CATEGORIES:
        key = re.sub(r"[^a-z0-9 ]", " ", name.lower())
        if key in tl or (num == 3 and "fuel" in tl and "energy" in tl):
            return num, name
    return None


def parse_number(val: str) -> float | None:
    if not val:
        return None
    s = str(val).replace(",", "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def classify_spend_share(method_text: str, pct_primary: float | None) -> tuple[float, float, float]:
    """
    Map CDP C6.5 / 7.8 methodology text & % supplier/primary data into
    (SpendShare_base, SpendShare_lb, SpendShare_ub) in [0, 1].
    """
    mt = str(method_text).lower()
    has_spend = "spend" in mt or "eeio" in mt or "economic input-output" in mt
    has_hybrid = "hybrid" in mt
    has_avg = "average-data" in mt or "average data" in mt
    has_supplier = "supplier-specific" in mt or "supplier specific" in mt

    if has_spend and not (has_hybrid or has_avg or has_supplier):
        return 1.0, 1.0, 1.0
    if has_hybrid or (has_spend and (has_avg or has_supplier)):
        # If % primary data is reported, residual is split 50% midpoint with 0%/100% bounds
        prim = min(max((pct_primary or 0.0) / 100.0, 0.0), 1.0)
        rem = 1.0 - prim
        return 0.5 * rem, 0.0, rem
    if has_supplier and not has_spend:
        return 0.0, 0.0, 0.0
    if has_avg and not has_spend:
        return 0.0, 0.0, 0.0
    return float("nan"), float("nan"), float("nan")


def document_signals(page_texts: list[str]) -> dict[str, float | int]:
    """Extract assurance indicators and physical throughput units from PDF page texts."""
    full_low = "\n".join(page_texts).lower()
    has_isae_or_aa = ("isae 3000" in full_low) or ("aa1000" in full_low) or ("assurance" in full_low)
    assur_reasonable = int(has_isae_or_aa and bool(re.search(r"reasonable\s+assurance|high\s+assurance", full_low)))
    assur_limited = int(has_isae_or_aa and bool(re.search(r"limited\s+assurance|moderate\s+assurance", full_low)))
    assur_big4 = int(has_isae_or_aa and bool(re.search(r"pwc|pricewaterhouse|deloitte|\bey\b|ernst\s*&\s*young|kpmg", full_low)))
    assur_eng = int(has_isae_or_aa and bool(re.search(r"\bdnv\b|bureau\s+veritas|\bsgs\b|\btuv\b|\berm\b|lloyd|\blrqa\b|\bapex\b", full_low)))

    def _first_qty(pattern: str) -> float:
        m = re.search(pattern, full_low)
        if not m:
            return float("nan")
        val = parse_number(m.group(1))
        return float(val) if val is not None and val > 0 else float("nan")

    mwh = _first_qty(r"(\d[\d,\.]{1,12})\s*mwh\b")
    gj = _first_qty(r"(\d[\d,\.]{1,12})\s*gj\b")
    tkm = _first_qty(r"(\d[\d,\.]{1,12})\s*tkm\b")
    m2 = _first_qty(r"(\d[\d,\.]{1,12})\s*(?:m²|m2|sqm)\b")
    tonnes = _first_qty(r"(\d[\d,\.]{1,12})\s*tonnes\b(?!\s*(?:of\s+)?co2)")

    return {
        "Assur_Reasonable": assur_reasonable,
        "Assur_Limited": assur_limited,
        "Assur_Big4": assur_big4,
        "Assur_Engineering": assur_eng,
        "pdf_energy_mwh": mwh,
        "pdf_physical_gj": gj,
        "pdf_physical_tkm": tkm,
        "pdf_physical_m2": m2,
        "pdf_physical_tonnes": tonnes,
    }


def parse_report_pdf(pdf_path: Path, ticker: str = "", year: int | None = None) -> list[dict]:
    """Scope 3 category rows (and Scope 1/3 totals) from a CDP C6.5/7.8, ISSB/AASB S2, TCFD or CSRD PDF."""
    import pdfplumber
    from pypdf import PdfReader

    # Fast pre-filter with pypdf so pdfplumber only inspects pages mentioning Scope 3
    target_pages: set[int] = set()
    page_texts: list[str] = []
    try:
        reader = PdfReader(str(pdf_path))
        for idx, p in enumerate(reader.pages, start=1):
            raw_t = p.extract_text() or ""
            page_texts.append(raw_t)
            t = raw_t.lower()
            if "scope 3" in t or "c6.5" in t or "7.8" in t:
                target_pages.add(idx)
    except Exception:
        target_pages = set()

    if not target_pages:
        return []

    meta_signals = document_signals(page_texts)

    rows = []
    in_c65 = False
    with pdfplumber.open(pdf_path) as pdf:
        for pno in sorted(target_pages):
            if pno > len(pdf.pages):
                continue
            page = pdf.pages[pno - 1]
            txt = page.extract_text() or ""
            tl = txt.lower()
            is_issb_s3 = "scope 3" in tl and any(
                k in tl for k in ("purchased goods and services", "category 1", "aasb s2", "ifrs s2", "issb", "tcfd")
            )
            if re.search(r"\b(C6\.5|7\.8)\b", txt) and "scope 3" in tl:
                in_c65 = True
            elif in_c65 and re.search(r"\b(C6\.7|C7\.|7\.9|7\.10|C10\.1)\b", txt):
                # Stop once we pass C6.5 / 7.8 into C6.7 / C7 / C10
                if not re.search(r"\b(C6\.5|7\.8)\b", txt):
                    in_c65 = False
                    continue

            if not (in_c65 or is_issb_s3):
                # Fallback: capture summary Scope 3 / primary-data rows in SECR / TCFD / CSRD reports
                if "scope 3" in tl and any(u in tl for u in ("tco2", "co2e", "tonnes", "ktco2", "mtco2", "primary data")):
                    tbl_scale = 1_000_000.0 if re.search(r"\bmt\s*co2", tl) else (1_000.0 if re.search(r"\bkt\s*co2", tl) else 1.0)
                    for table in page.extract_tables() or []:
                        for raw_row in table:
                            cells = [str(c or "").replace("\n", " ").strip() for c in raw_row]
                            if len(cells) < 2:
                                continue
                            c0 = cells[0].lower()
                            if ("total scope 3" in c0 or "gross scope 3" in c0 or re.search(r"^scope\s*3(\s+emissions|\s+total)?$", c0)) and "intensity" not in c0:
                                val = next((parse_number(c) for c in cells[1:] if parse_number(c) is not None), None)
                                if val and val > 0:
                                    r_scale = 1_000_000.0 if "mt" in c0 else (1_000.0 if "kt" in c0 else tbl_scale)
                                    rows.append(
                                        {
                                            "ticker": ticker,
                                            "year": year,
                                            "pdf_file": pdf_path.name,
                                            "page": pno,
                                            "cat_num": 0,
                                            "cat_name": "Total Scope 3",
                                            "eval_status": "Disclosed",
                                            "tco2e": val * r_scale,
                                            "methodology": "",
                                            "pct_primary_data": None,
                                            "SpendShare_base": float("nan"),
                                            "SpendShare_lb": float("nan"),
                                            "SpendShare_ub": float("nan"),
                                        }
                                    )
                continue

            page_rows_before = len(rows)
            for table in page.extract_tables() or []:
                for raw_row in table:
                    cells = [str(c or "").replace("\n", " ").strip() for c in raw_row]
                    if not cells:
                        continue
                    cat = match_scope3_category(cells[0])
                    if not cat:
                        continue
                    cat_num, cat_name = cat
                    status = cells[1] if len(cells) > 1 else ""
                    tco2e = parse_number(cells[2]) if len(cells) > 2 else None
                    method_text = cells[3] if len(cells) > 3 else ""
                    pct_prim = parse_number(cells[4]) if len(cells) > 4 else None
                    base, lb, ub = classify_spend_share(method_text, pct_prim)
                    rows.append(
                        {
                            "ticker": ticker,
                            "year": year,
                            "pdf_file": pdf_path.name,
                            "page": pno,
                            "cat_num": cat_num,
                            "cat_name": cat_name,
                            "eval_status": status,
                            "tco2e": tco2e,
                            "methodology": method_text[:300],
                            "pct_primary_data": pct_prim,
                            "SpendShare_base": base,
                            "SpendShare_lb": lb,
                            "SpendShare_ub": ub,
                        }
                    )

            # Line-by-line text/regex fallback when extract_tables() misses borderless tables
            if len(rows) == page_rows_before and any(u in tl for u in ("tco2", "co2e", "tonnes", "kt", "mt")):
                page_scale = 1_000_000.0 if re.search(r"\bmt\s*co2|\(mt\)|million\s+tonnes", tl) else (1_000.0 if re.search(r"\bkt\s*co2|\(kt\)|thousand\s+tonnes", tl) else 1.0)
                for ln in txt.splitlines():
                    ln_s = ln.strip()
                    ln_l = ln_s.lower()
                    if not ln_s or "intensity" in ln_l or "intensität" in ln_l or "target" in ln_l or "reduction" in ln_l:
                        continue
                    cat = match_scope3_category(ln_s)
                    if cat:
                        nums = re.findall(r"\b\d{1,3}(?:,\d{3})*(?:\.\d+)?\b", ln_s)
                        # Filter out bare years like 2024/2025/2026
                        vals = [float(n.replace(",", "")) for n in nums if n not in ("2020", "2021", "2022", "2023", "2024", "2025", "2026")]
                        if vals:
                            r_scale = 1_000_000.0 if re.search(r"\bmt\b", ln_l) else (1_000.0 if re.search(r"\bkt\b", ln_l) else page_scale)
                            base, lb, ub = classify_spend_share(ln_s, None)
                            rows.append(
                                {
                                    "ticker": ticker,
                                    "year": year,
                                    "pdf_file": pdf_path.name,
                                    "page": pno,
                                    "cat_num": cat[0],
                                    "cat_name": cat[1],
                                    "eval_status": "Disclosed",
                                    "tco2e": vals[0] * r_scale,
                                    "methodology": ln_s[:200],
                                    "pct_primary_data": None,
                                    "SpendShare_base": base,
                                    "SpendShare_lb": lb,
                                    "SpendShare_ub": ub,
                                }
                            )
                    elif re.search(r"\b(?:total\s+scope\s*3|gross\s+scope\s*3|scope\s*3\s+(?:total|emissions)|summe\s+scope\s*3|scope-3-emissionen)\b", ln_l):
                        nums = re.findall(r"\b\d{1,3}(?:,\d{3})*(?:\.\d+)?\b", ln_s)
                        vals = [float(n.replace(",", "")) for n in nums if n not in ("1", "3", "2020", "2021", "2022", "2023", "2024", "2025", "2026")]
                        if vals and vals[0] > 0:
                            r_scale = 1_000_000.0 if re.search(r"\bmt\b", ln_l) else (1_000.0 if re.search(r"\bkt\b", ln_l) else page_scale)
                            pct_m = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", ln_s)
                            pct_prim = float(pct_m.group(1)) if (pct_m and "primary" in ln_l) else None
                            base, lb, ub = classify_spend_share(ln_s, pct_prim)
                            rows.append(
                                {
                                    "ticker": ticker,
                                    "year": year,
                                    "pdf_file": pdf_path.name,
                                    "page": pno,
                                    "cat_num": 0,
                                    "cat_name": "Total Scope 3 (Text Fallback)",
                                    "eval_status": "Disclosed",
                                    "tco2e": vals[0] * r_scale,
                                    "methodology": ln_s[:200],
                                    "pct_primary_data": pct_prim,
                                    "SpendShare_base": base,
                                    "SpendShare_lb": lb,
                                    "SpendShare_ub": ub,
                                }
                            )
                    elif re.search(r"\b(?:total\s+scope\s*1|gross\s+scope\s*1|scope\s*1\s+(?:total|emissions|direct)|summe\s+scope\s*1|scope-1-emissionen)\b", ln_l) and "scope 2" not in ln_l and "scope 3" not in ln_l:
                        nums = re.findall(r"\b\d{1,3}(?:,\d{3})*(?:\.\d+)?\b", ln_s)
                        vals = [float(n.replace(",", "")) for n in nums if n not in ("1", "2020", "2021", "2022", "2023", "2024", "2025", "2026")]
                        if vals and vals[0] > 0:
                            r_scale = 1_000_000.0 if re.search(r"\bmt\b", ln_l) else (1_000.0 if re.search(r"\bkt\b", ln_l) else page_scale)
                            rows.append(
                                {
                                    "ticker": ticker,
                                    "year": year,
                                    "pdf_file": pdf_path.name,
                                    "page": pno,
                                    "cat_num": -1,
                                    "cat_name": "Total Scope 1 (Text Fallback)",
                                    "eval_status": "Disclosed",
                                    "tco2e": vals[0] * r_scale,
                                    "methodology": "",
                                    "pct_primary_data": None,
                                    "SpendShare_base": float("nan"),
                                    "SpendShare_lb": float("nan"),
                                    "SpendShare_ub": float("nan"),
                                }
                            )
    for r in rows:
        r.update(meta_signals)
    return rows



def parse_pdf_file(pf: Path) -> list[dict]:
    """`parse_report_pdf` with unit and year taken from a `<unit>_<year>.pdf` file name."""
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    m = re.match(r"^([A-Za-z0-9._-]+)_(\d{4})", pf.stem)
    tk = m.group(1) if m else pf.stem
    yr = int(m.group(2)) if m else None
    try:
        return parse_report_pdf(pf, ticker=tk, year=yr)
    except Exception as exc:  # one unreadable PDF must not stop the rest
        print(f"[report_pdfs] skipping {pf.name}: {exc}", flush=True)
        return []


def _exact_sum(s: pd.Series) -> float:
    """Correctly rounded sum of the non-missing values (NaN when there are none).

    Unlike a grouped `sum`, the result does not depend on the order rows arrive in.
    """
    vals = s.dropna()
    return math.fsum(vals) if len(vals) else float("nan")


def summarize_report_rows(cat_df: pd.DataFrame) -> pd.DataFrame:
    """Unit-year-PDF summary of `parse_report_pdf` rows."""
    # Separate Scope 1 (cat_num == -1) from Scope 3 (cat_num >= 0)
    s1_df = cat_df[cat_df["cat_num"] == -1].dropna(subset=["tco2e"])
    s1_agg = s1_df.groupby(["ticker", "year", "pdf_file"], as_index=False)["tco2e"].first().rename(columns={"tco2e": "S1_disclosed"})

    # Emission-weighted SpendShare at firm-year level (preserve NaN when methodology is unreported)
    valid = cat_df[cat_df["cat_num"] >= 0].dropna(subset=["tco2e"]).copy()
    valid["w_base"] = valid["tco2e"] * valid["SpendShare_base"]
    valid["w_lb"] = valid["tco2e"] * valid["SpendShare_lb"]
    valid["w_ub"] = valid["tco2e"] * valid["SpendShare_ub"]
    summary = valid.groupby(["ticker", "year", "pdf_file"], as_index=False).agg(
        S3_disclosed_cat_sum=("tco2e", _exact_sum),
        n_cats_with_emissions=("tco2e", "count"),
        w_base_sum=("w_base", _exact_sum),
        w_lb_sum=("w_lb", _exact_sum),
        w_ub_sum=("w_ub", _exact_sum),
    )
    summary["SpendShare_base"] = summary["w_base_sum"] / summary["S3_disclosed_cat_sum"].replace(0, float("nan"))
    summary["SpendShare_lb"] = summary["w_lb_sum"] / summary["S3_disclosed_cat_sum"].replace(0, float("nan"))
    summary["SpendShare_ub"] = summary["w_ub_sum"] / summary["S3_disclosed_cat_sum"].replace(0, float("nan"))
    if not s1_agg.empty:
        summary = summary.merge(s1_agg, on=["ticker", "year", "pdf_file"], how="outer")

    # Attach assurance & physical throughput metadata per (ticker, year, pdf_file)
    meta_cols = [
        c
        for c in [
            "Assur_Reasonable",
            "Assur_Limited",
            "Assur_Big4",
            "Assur_Engineering",
            "pdf_energy_mwh",
            "pdf_physical_gj",
            "pdf_physical_tkm",
            "pdf_physical_m2",
            "pdf_physical_tonnes",
        ]
        if c in cat_df.columns
    ]
    if meta_cols:
        meta_agg = cat_df.groupby(["ticker", "year", "pdf_file"], as_index=False)[meta_cols].first()
        summary = summary.merge(meta_agg, on=["ticker", "year", "pdf_file"], how="left")

    # Compute PDF-based CAR across consecutive years when cat_num 1..15 are present
    s3_cats = cat_df[(cat_df["cat_num"] >= 1) & (cat_df["cat_num"] <= 15) & (cat_df["tco2e"] > 0)].copy()
    if not s3_cats.empty:
        active_sets = s3_cats.groupby(["ticker", "year"])["cat_num"].apply(set).to_dict()
        car_rows = []
        for (tk, yr), curr_set in active_sets.items():
            prev_set = active_sets.get((tk, int(yr) - 1))
            if prev_set and len(prev_set) > 0:
                car_rows.append({"ticker": tk, "year": yr, "pdf_car": len(prev_set - curr_set) / len(prev_set)})
        if car_rows:
            summary = summary.merge(pd.DataFrame(car_rows), on=["ticker", "year"], how="left")
    return summary


@register_source
class ReportPDFs(Source):
    name = "report_pdfs"
    provider = "Public corporate CDP Climate Change responses and sustainability report PDFs"
    pillar = ("carbon_accounting",)
    unit_key = "firm"
    frequency = "year"
    licence = "Corporate Public Disclosure (extracted factual figures)"
    redistribution = "open"
    tier = "scoped"
    outputs = ("cdp_pdf_c65_extracted.csv", "cdp_pdf_firm_year_summary.csv")
    workers = 4

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        files = sorted(home.raw(self.name).glob("*.pdf"))
        if not files:
            raise SourceUnavailable(f"{self.name}: place <unit>_<year>.pdf files in {home.raw(self.name)}")
        return files

    def build(self, home: DataHome) -> list[Path]:
        files = self.fetch(home)
        rows: list[dict] = []
        with ProcessPoolExecutor(max_workers=self.workers) as ex:
            for part in ex.map(parse_pdf_file, files):  # in file order, so output is deterministic
                rows.extend(part)
        cat_df = pd.DataFrame(rows)
        out_rows, out_summary = (home.processed / f for f in self.outputs)
        cat_df.to_csv(out_rows, index=False)
        written = [out_rows]
        if not cat_df.empty:
            summarize_report_rows(cat_df).to_csv(out_summary, index=False)
            written.append(out_summary)
        return written
