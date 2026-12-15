"""
causaterra.packs.carbon_accounting.sources.esrs_ixbrl
ESEF annual reports with ESRS sustainability statements (inline XBRL, 2024 onward):

- fetch: French issuers' Universal Registration Document packages from the AMF's officially
  appointed mechanism (BDIF), saved as `raw/esrs_ixbrl/<unit>_<fiscal year>.zip`. Packages
  for other countries can be placed in the same folder under the same naming.
- build: scans every package for ESRS/GHG iXBRL facts and, because many 2024 reports tag
  little, for E1-6 tables (Scope 1/2/3 totals, Scope 3 categories, share of Scope 3 from
  primary data) and assurance statements (level, provider type), in English and French.

Output `eu_esrs_ixbrl_extracted.csv`: unit, period_end, document id, concept, value, unit of measure.
"""

from __future__ import annotations

import io
import json
import re
import time
import unicodedata
import urllib.request
import warnings
import zipfile
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from causaterra.warehouse.home import DataHome
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source

DOC_SUFFIXES = (".xhtml", ".html", ".htm")
FACT_TOKENS = ("esrs", "scope3", "scope1", "scope2", "ghg", "emission", "primarydata", "spend")
ASSURANCE_TRIGGERS = (
    "isae 3000", "aa1000", "assurance limitée", "assurance raisonnable", "limited assurance", "reasonable assurance",
)
ASSURANCE_PATTERNS = {
    "esrs:AssuranceReasonable": r"reasonable\s+assurance|assurance\s+raisonnable|high\s+assurance",
    "esrs:AssuranceLimited": r"limited\s+assurance|assurance\s+limitée|assurance\s+modérée",
    "esrs:AssuranceBig4": r"pwc|pricewaterhouse|deloitte|\bey\b|ernst\s*&\s*young|kpmg|mazars|forvis",
    "esrs:AssuranceEngineering": r"\bdnv\b|bureau\s+veritas|\bsgs\b|\btuv\b|\berm\b|lloyd|\blrqa\b|\bapex\b",
}
_EXCL_INTENSITY = ("intensité", "intensity", "pourcentage", "percentage")
_EXCL_BIOGENIC = ("biogénique", "biogenic")


def parse_number(txt: object) -> float | None:
    """First number in a cell, accepting French formatting (spaces as thousands, comma decimals)."""
    s = re.sub(r"[\s\xa0 ]", "", str(txt)).replace(",", ".").replace("%", "")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def _is_scope1(lbl: str) -> bool:
    hit = (
        "émissions brutes de ges du scope 1" in lbl
        or "total des émissions de ges du scope 1" in lbl
        or "total des émissions du scope 1" in lbl
        or "gross scope 1 ghg emissions" in lbl
        or "total scope 1" in lbl
        or re.search(r"\bscope\s*1\s*(?:\(|total|direct|brut)", lbl)
    )
    return bool(hit) and "scope 2" not in lbl and "scope 3" not in lbl and not any(
        t in lbl for t in (*_EXCL_INTENSITY, *_EXCL_BIOGENIC)
    )


def _is_scope2(lbl: str) -> bool:
    hit = (
        "émissions brutes de ges du scope 2" in lbl
        or "total des émissions de ges du scope 2" in lbl
        or "gross scope 2" in lbl
        or "total scope 2" in lbl
        or re.search(r"\bscope\s*2\b.*(?:location|market|basé|brut|total)", lbl)
    )
    return bool(hit) and "scope 1" not in lbl and "scope 3" not in lbl and not any(t in lbl for t in _EXCL_INTENSITY)


def _is_scope3(lbl: str) -> bool:
    hit = (
        "émissions brutes de ges du scope 3" in lbl
        or "total des émissions de ges du scope 3" in lbl
        or "total des émissions du scope 3" in lbl
        or "gross scope 3 ghg emissions" in lbl
        or "total scope 3" in lbl
        or re.search(r"\bscope\s*3\s*(?:\(|total|indirect|brut)", lbl)
    )
    return bool(hit) and not any(t in lbl for t in (*_EXCL_INTENSITY, *_EXCL_BIOGENIC))


def _row_scale(lbl: str, table_scale: float) -> float:
    if re.search(r"\bmt\b|mtco2", lbl):
        return 1_000_000.0
    if re.search(r"\bkt\b|ktco2", lbl):
        return 1_000.0
    return table_scale


def scan_esrs_document(raw_bytes: bytes, unit: str, period_end: str, doc_id: str) -> list[dict]:
    """Facts from one (X)HTML report: assurance flags, ESRS/GHG iXBRL tags and E1-6 table rows.

    Tags and tables are read only from documents that carry an assurance statement (the
    sustainability statement); other documents yield nothing.
    """
    from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    txt = raw_bytes.decode("utf-8", "ignore")
    # Drop heavy non-tabular payloads (styles, scripts, SVG, inline images) before parsing.
    txt = re.sub(r"<(?:style|script|svg)\b[^>]*>.*?</(?:style|script|svg)>", "", txt, flags=re.I | re.S)
    txt = re.sub(r"data:image/[^\"'\s>]+", "", txt, flags=re.I)
    txt = re.sub(r"<sub>\s*2\s*</sub>|₂", "2", txt, flags=re.I)
    soup = BeautifulSoup(txt, "lxml")
    rows: list[dict] = []

    def add(concept, value, uom, pe=period_end):
        rows.append({"ticker": unit, "period_end": pe, "fxo_id": doc_id, "concept": concept, "value": value, "unit": uom})

    doc_low = soup.get_text(" ", strip=True).lower()
    if not any(k in doc_low for k in ASSURANCE_TRIGGERS):
        return rows
    for concept, pat in ASSURANCE_PATTERNS.items():
        if re.search(pat, doc_low):
            add(concept, 1, "flag")

    # 1. Inline XBRL facts
    for tag in soup.find_all(re.compile(r"^(ix:)?(nonfraction|nonnumeric)$", re.I)):
        name = str(tag.get("name", ""))
        if any(tok in name.lower() for tok in FACT_TOKENS):
            add(name, tag.get_text(" ", strip=True).replace(",", "").replace(" ", ""), tag.get("unitref", ""))

    # 2. E1-6 tables (sustainability statements in English or French)
    for tbl in soup.find_all("table"):
        t_low = re.sub(r"\s+", " ", tbl.get_text(" ", strip=True).lower())
        if "scope 3" not in t_low or "iro" in t_low:
            continue
        trs = tbl.find_all("tr")
        if len(trs) < 2:
            continue
        yr_cols: dict[int, int] = {}  # column index -> reporting year, from the first header-like row
        for tr in trs[:3]:
            cells = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in tr.find_all(["td", "th"])]
            for ci, c in enumerate(cells):
                ym = re.search(r"\b(202[4-6])\b", c)
                if ym:
                    yr_cols[ci] = int(ym.group(1))
            if yr_cols:
                break
        if not yr_cols:
            continue
        tbl_scale = (
            1_000_000.0
            if re.search(r"\bmt\s*co2|millions?\s+de\s+t", t_low)
            else (1_000.0 if re.search(r"\bkt\s*co2|milliers?\s+de\s+t", t_low) else 1.0)
        )

        for tr in trs:
            cells = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in tr.find_all(["td", "th"])]
            if len(cells) < 2:
                continue
            # Some tables put a code in the first column and the label in the second.
            lbl = " ".join(cells[:2]).lower() if len(cells) >= 3 else cells[0].lower()

            def year_values(positive: bool, percent: bool = False):
                for ci, yr in yr_cols.items():
                    if ci < len(cells):
                        v = parse_number(cells[ci])
                        if v is None:
                            continue
                        if percent and 0 <= v <= 100:
                            yield yr, v
                        elif positive and v > 0:
                            yield yr, v

            if ("données primaires" in lbl or "primary data" in lbl) and "scope 3" in lbl:
                for yr, v in year_values(False, percent=True):
                    add("esrs:PercentageOfScope3GHGEmissionsCalculatedUsingPrimaryData", v, "percent", f"{yr}-12-31")
            elif ("spend-based" in lbl or "données monétaires" in lbl or "approche monétaire" in lbl) and "scope 3" in lbl:
                for yr, v in year_values(False, percent=True):
                    add("esrs:PercentageOfScope3GHGEmissionsCalculatedUsingPrimaryData", 100.0 - v, "percent", f"{yr}-12-31")
            else:
                if _is_scope1(lbl):
                    concept = "esrs:GrossScope1GHGEmissions"
                elif _is_scope2(lbl):
                    concept = "esrs:GrossScope2LocationBasedGHGEmissions"
                elif _is_scope3(lbl):
                    concept = "esrs:GrossScope3GHGEmissions"
                else:
                    cat_m = re.search(r"\bcat(?:égorie|egory|\.?)\s*(\d{1,2})\b", lbl)
                    if not (cat_m and 1 <= int(cat_m.group(1)) <= 15):
                        continue
                    concept = f"esrs:Scope3Category{int(cat_m.group(1))}GHGEmissions"
                scale = _row_scale(lbl, tbl_scale)
                for yr, v in year_values(True):
                    add(concept, v * scale, "tCO2e", f"{yr}-12-31")
    return rows


def scan_package(path: Path) -> list[dict]:
    """Facts from `<unit>_<year>.zip|.xhtml|.html`; zip members are scanned one by one."""
    m = re.match(r"^([A-Za-z0-9._-]+)_(\d{4})", path.stem)
    unit = m.group(1) if m else path.stem
    period_end = f"{m.group(2)}-12-31" if m else ""
    if path.suffix.lower() in DOC_SUFFIXES:
        return scan_esrs_document(path.read_bytes(), unit, period_end, path.name)
    out: list[dict] = []
    if path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as zf:
                for member in zf.namelist():
                    if member.lower().endswith(DOC_SUFFIXES):
                        out.extend(scan_esrs_document(zf.read(member), unit, period_end, f"{path.name}:{member}"))
        except Exception as exc:  # a corrupt package must not stop the rest
            print(f"[esrs_ixbrl] skipping {path.name}: {exc}")
    return out


def _norm_fr(s: object) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"\b(sa|se|sca|sas|group|groupe|compagnie|societe|the|le|la|les)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


@register_source
class ESRSiXBRL(Source):
    name = "esrs_ixbrl"
    provider = "ESEF/ESRS annual reports; French packages from the AMF BDIF (officially appointed mechanism)"
    pillar = ("carbon_accounting",)
    unit_key = "firm"
    frequency = "year"
    licence = "EU Statutory Public Filing / Open Access"
    redistribution = "open"
    outputs = ("eu_esrs_ixbrl_extracted.csv",)
    fiscal_years = (2024, 2025)
    workers = 4

    BDIF = "https://bdif.amf-france.org/back/api/v1"
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json",
        "Referer": "https://bdif.amf-france.org/",
    }

    def packages(self, home: DataHome) -> list[Path]:
        raw = home.raw(self.name)
        return [p for p in sorted(raw.iterdir()) if p.suffix.lower() in (*DOC_SUFFIXES, ".zip")]

    # -- fetch: AMF BDIF Universal Registration Documents for .PA units --------------------
    def _french_units(self, home: DataHome) -> pd.DataFrame:
        if not home.universe.exists():
            raise SourceUnavailable(f"no firm universe at {home.universe}")
        uni = pd.read_csv(home.universe)
        fr = uni[uni["ticker"].astype(str).str.endswith(".PA")].drop_duplicates("ticker").copy()
        ids = home.processed / "universe_identifier_crosswalk.csv"
        if ids.exists():
            fr = fr.merge(pd.read_csv(ids)[["ticker", "isin", "lei"]].drop_duplicates("ticker"), on="ticker", how="left")
        else:
            fr["isin"] = pd.NA
            fr["lei"] = pd.NA
        return fr

    def _match_documents(self, fr: pd.DataFrame) -> pd.DataFrame:
        by_name = {_norm_fr(r["company_hint"]): r["ticker"] for _, r in fr.iterrows() if _norm_fr(r["company_hint"])}
        by_isin = {str(r["isin"]).strip().upper(): r["ticker"] for _, r in fr.iterrows() if pd.notna(r["isin"])}
        by_lei = {str(r["lei"]).strip().upper(): r["ticker"] for _, r in fr.iterrows() if pd.notna(r["lei"])}
        first_index_year = min(self.fiscal_years) + 1  # a URD filed in year t covers fiscal year t-1
        matched, offset, size = [], 0, 100
        while offset < 2500:
            url = f"{self.BDIF}/informations?typesDocument=DocumentEnregistrementUniversel&from={offset}&size={size}"
            req = urllib.request.Request(url, headers=self.HEADERS)
            rows = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8")).get("result") or []
            if not rows:
                break
            min_yr = min((r.get("indexYear") or 9999) for r in rows)
            for doc in rows:
                idx_yr = doc.get("indexYear")
                if not idx_yr or int(idx_yr) < first_index_year:
                    continue
                fy = int(doc.get("anneeComptable") or (int(idx_yr) - 1))
                if fy not in self.fiscal_years:
                    continue
                zips = [d for d in (doc.get("documents") or []) if str(d.get("format", "")).upper() == "ZIP" and d.get("path")]
                if not zips:
                    continue
                tk = None
                for soc in doc.get("societes") or []:
                    s_lei = str(soc.get("lei") or "").strip().upper()
                    s_isin = str(soc.get("isin") or "").strip().upper()
                    s_name = _norm_fr(soc.get("raisonSociale") or "")
                    tk = by_lei.get(s_lei) or by_isin.get(s_isin) or by_name.get(s_name)
                    if not tk:
                        tk = next((t for k, t in by_name.items() if len(k) >= 5 and (k in s_name or s_name in k)), None)
                    if tk:
                        break
                if tk:
                    matched.append({"ticker": tk, "fy": fy, "path": zips[0]["path"]})
            if min_yr < first_index_year:
                break
            offset += size
        return pd.DataFrame(matched).drop_duplicates(["ticker", "fy"]) if matched else pd.DataFrame()

    def _download(self, row: dict, raw: Path, refresh: bool) -> Path | None:
        import requests

        out = raw / f"{row['ticker']}_{int(row['fy'])}.zip"
        if not refresh and out.exists() and out.stat().st_size > 1000:
            return out
        for attempt in range(3):
            try:
                with requests.get(f"{self.BDIF}/documents/{row['path']}", headers=self.HEADERS, stream=True, timeout=(20, 90)) as r:
                    r.raise_for_status()
                    tmp = out.with_suffix(".part")
                    with open(tmp, "wb") as fh:
                        for chunk in r.iter_content(chunk_size=1 << 18):
                            fh.write(chunk)
                    tmp.replace(out)
                time.sleep(0.4)
                return out
            except Exception as exc:
                print(f"[{self.name}] {out.name}: attempt {attempt + 1} failed: {exc}")
                time.sleep(2 * (attempt + 1))
        return None

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        raw = home.raw(self.name)
        docs = self._match_documents(self._french_units(home))
        with ThreadPoolExecutor(max_workers=2) as ex:
            got = list(ex.map(lambda r: self._download(r, raw, refresh), docs.to_dict("records")))
        return [p for p in got if p is not None]

    # -- build: scan every package ----------------------------------------------------------
    def build(self, home: DataHome) -> list[Path]:
        files = self.packages(home)
        if not files:
            raise SourceUnavailable(f"{self.name}: no packages in {home.raw(self.name)}")
        rows: list[dict] = []
        with ProcessPoolExecutor(max_workers=self.workers) as ex:
            for part in ex.map(scan_package, files):  # in file order, so output is deterministic
                rows.extend(part)
        out = home.processed / self.outputs[0]
        pd.DataFrame(rows).to_csv(out, index=False)
        return [out]
