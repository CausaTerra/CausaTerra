"""
causaterra.warehouse.filings
Structured-filings sources: annual financial facts taken straight from regulators' XBRL feeds.

`sec_edgar_facts` (`tier="scoped"`, US public domain): SEC EDGAR `companyfacts`, which carries both
us-gaap (10-K) and ifrs-full (20-F / 40-F) facts. For each firm it keeps, per fiscal period and
currency, **both** the value as first reported and the latest restated value, with their filing
dates, so a study can choose point-in-time data and avoid look-ahead.

Credentials: the SEC requires every automated client to identify itself with a real contact.
Set `SEC_USER_AGENT` (environment or `<home>/.env`), e.g. `Org Name admin@org.example`.
CausaTerra never invents one.

Firms are linked to a CIK from the universe's `cik` column, else by exact ticker, else by an exact
normalised-name match that must be unique. The match type is stored; nothing fuzzy is accepted.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
from datetime import date
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, read_table_file, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import (
    _RateLimited,
    _read_cache,
    _text,
    _universe_rows,
    _write_cache,
    normalize_name,
    upsert_firms,
)

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
ANNUAL_FORMS = frozenset({"10-K", "20-F", "40-F", "10-K/A", "20-F/A", "40-F/A"})
NON_CURRENCY_UNITS = frozenset({"shares", "pure"})

# concept -> (taxonomy, tag) candidates, best first. The best tag *available for a period* wins.
CONCEPTS: dict[str, tuple[tuple[str, str], ...]] = {
    "total_assets": (("us-gaap", "Assets"), ("ifrs-full", "Assets")),
    "total_revenue": (
        ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
        ("us-gaap", "Revenues"),
        ("us-gaap", "SalesRevenueNet"),
        ("ifrs-full", "Revenue"),
    ),
    "net_income": (
        ("us-gaap", "NetIncomeLoss"),
        ("ifrs-full", "ProfitLoss"),
        ("ifrs-full", "ProfitLossAttributableToOwnersOfParent"),
    ),
    "total_debt": (
        ("us-gaap", "LongTermDebt"),
        ("us-gaap", "LongTermDebtNoncurrent"),
        ("ifrs-full", "NoncurrentFinancialLiabilities"),
        ("ifrs-full", "Borrowings"),
    ),
    "capex": (
        ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"),
        ("ifrs-full", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
    ),
    "rnd_expense": (
        ("us-gaap", "ResearchAndDevelopmentExpense"),
        ("ifrs-full", "ResearchAndDevelopmentExpense"),
    ),
}


def clean_cik(value: object) -> int | None:
    if value is None or pd.isna(value):
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits) if digits else None


def match_ciks(uni: pd.DataFrame, sec_tickers: dict[str, Any]) -> pd.DataFrame:
    """
    Link each universe firm to a CIK. Order: the universe's own `cik`, exact ticker, unique exact
    normalised name. Returns `firm_id, cik, match, sec_title, sec_ticker` (`cik` is NA when unmatched).
    """
    sec = pd.DataFrame.from_dict(sec_tickers, orient="index")
    by_ticker = {str(t).upper(): r for t, r in zip(sec["ticker"], sec.to_dict("records"), strict=True)}
    sec["norm"] = sec["title"].map(normalize_name)
    name_groups = sec.groupby("norm")["cik_str"].nunique()
    by_name = {n: g.iloc[0].to_dict() for n, g in sec.groupby("norm") if name_groups[n] == 1}
    by_cik = {int(r["cik_str"]): r for r in sec.to_dict("records")}
    ambiguous_names = set(name_groups[name_groups > 1].index)

    rows = []
    for _, row in uni.iterrows():
        cik, match, rec = clean_cik(_text(row, "cik")), "unmatched", None
        if cik is not None:
            match, rec = "cik", by_cik.get(cik)
        elif (tk := _text(row, "ticker")) and tk.upper() in by_ticker:
            rec = by_ticker[tk.upper()]
            cik, match = int(rec["cik_str"]), "ticker"
        elif name := normalize_name(_text(row, "name")):
            if name in by_name:
                rec = by_name[name]
                cik, match = int(rec["cik_str"]), "name_exact"
            elif name in ambiguous_names:
                match = "ambiguous"
        rows.append(
            {
                "firm_id": str(row["firm_id"]),
                "cik": cik,
                "match": match,
                "sec_title": (rec or {}).get("title"),
                "sec_ticker": (rec or {}).get("ticker"),
            }
        )
    return pd.DataFrame(rows)


def _period_days(entry: dict[str, Any]) -> int | None:
    start, end = entry.get("start"), entry.get("end")
    if not start or not end:
        return None
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def extract_annual_facts(facts: dict[str, Any], *, year_min: int = 2009) -> list[dict[str, Any]]:
    """
    Annual facts per concept, period end and currency unit, from a `companyfacts` `facts` object.

    Only annual forms count (10-K, 20-F, 40-F and amendments); flow facts must span 350-380 days (instant
    balance-sheet facts have no start). For every (concept, period_end, unit) the highest-priority tag that
    reports it is used. `value_first` is the value in the earliest filing, `value_latest` in the latest
    filing; `n_values` counts distinct values across filings (>1 means a restatement).
    """
    out: list[dict[str, Any]] = []
    for concept, candidates in CONCEPTS.items():
        chosen: dict[tuple[str, str], dict[str, Any]] = {}
        for rank, (taxonomy, tag) in enumerate(candidates):
            units = ((facts.get(taxonomy) or {}).get(tag) or {}).get("units") or {}
            for unit, entries in units.items():
                if unit in NON_CURRENCY_UNITS or "/" in unit:
                    continue
                versions: dict[str, list[dict[str, Any]]] = {}
                for e in entries:
                    if e.get("form") not in ANNUAL_FORMS or e.get("val") is None or not e.get("end"):
                        continue
                    days = _period_days(e)
                    if e.get("start") and not (350 <= (days or 0) <= 380):
                        continue
                    if int(e["end"][:4]) < year_min:
                        continue
                    versions.setdefault(e["end"], []).append(e)
                for end, vs in versions.items():
                    key = (end, unit)
                    if key in chosen and chosen[key]["_rank"] <= rank:
                        continue
                    vs = sorted(vs, key=lambda e: (e.get("filed") or "", e.get("accn") or ""))
                    chosen[key] = {
                        "_rank": rank,
                        "concept": concept,
                        "taxonomy": taxonomy,
                        "tag": tag,
                        "unit": unit,
                        "period_end": end,
                        "year": int(end[:4]),
                        "value_first": float(vs[0]["val"]),
                        "filed_first": vs[0].get("filed"),
                        "form_first": vs[0].get("form"),
                        "value_latest": float(vs[-1]["val"]),
                        "filed_latest": vs[-1].get("filed"),
                        "form_latest": vs[-1].get("form"),
                        "n_values": len({float(v["val"]) for v in vs}),
                    }
        out.extend({k: v for k, v in rec.items() if k != "_rank"} for rec in chosen.values())
    return sorted(out, key=lambda r: (r["concept"], r["period_end"], r["unit"]))


@register_source
class SECEdgarFacts(_RateLimited):
    name = "sec_edgar_facts"
    provider = "US SEC EDGAR XBRL companyfacts API, data.sec.gov (US government work, public domain)"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "US Public Domain"
    attribution = "U.S. Securities and Exchange Commission, EDGAR"
    redistribution = "open"
    tier = "scoped"
    credentials = ("SEC_USER_AGENT",)
    outputs = ("sec_edgar_crosswalk.parquet", "sec_edgar_facts.parquet")
    min_interval = 0.12  # the SEC fair-access limit is 10 requests/second
    year_min: ClassVar[int] = 2009  # XBRL financial data starts in 2009

    def _dir(self, home: DataHome) -> Path:
        return home.raw(self.name)

    def _fetch_one(self, url: str, ua: str) -> bytes | None:
        """The response body, or None on 404 (no such company / no facts)."""
        self._throttle()
        try:
            return http.get_bytes(url, timeout=60, headers={"User-Agent": ua, "Accept": "application/json"})
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        ua = self.require(home)["SEC_USER_AGENT"]
        uni = _universe_rows(self, home)
        raw = self._dir(home)
        index_path = raw / "index.json"
        index: dict[str, str] = {} if refresh else _read_cache(index_path)
        written = [index_path]
        try:
            tickers_path = raw / "company_tickers.json"
            if refresh or not tickers_path.exists():
                body = self._fetch_one(SEC_TICKERS_URL, ua)
                if body is None:
                    raise SourceUnavailable(f"{self.name}: SEC company_tickers.json not found")
                tickers_path.write_bytes(body)
            written.append(tickers_path)
            cw = match_ciks(uni, json.loads(tickers_path.read_text(encoding="utf-8")))
            cw_path = raw / "crosswalk.json"  # the matches this run made, so `build` needs no universe
            cw_path.write_text(cw.to_json(orient="records", force_ascii=False), encoding="utf-8")
            written.append(cw_path)
            for cik in sorted({int(c) for c in cw["cik"].dropna()}):
                path = raw / f"CIK{cik:010d}.json"
                if path.exists() and not refresh:
                    written.append(path)
                    continue
                if str(cik) in index and index[str(cik)] == "no_facts":
                    continue
                body = self._fetch_one(SEC_FACTS_URL.format(cik=cik), ua)
                if body is None:
                    index[str(cik)] = "no_facts"
                else:
                    path.write_bytes(body)
                    index[str(cik)] = "ok"
                    written.append(path)
                _write_cache(index_path, index)
        except urllib.error.HTTPError as exc:
            _write_cache(index_path, index)
            hint = " (is SEC_USER_AGENT a real contact?)" if exc.code in (403, 429) else ""
            raise SourceUnavailable(f"{self.name}: SEC HTTP {exc.code}{hint}; re-run to resume") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            _write_cache(index_path, index)
            raise SourceUnavailable(f"{self.name}: SEC request failed ({exc}); re-run to resume") from exc
        _write_cache(index_path, index)
        return written

    def build(self, home: DataHome) -> list[Path]:
        raw = self._dir(home)
        if not (raw / "crosswalk.json").exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); run with a universe first")
        cw = pd.read_json(raw / "crosswalk.json", orient="records", dtype={"firm_id": str, "cik": "Int64"})
        cw["firm_id"] = cw["firm_id"].astype(str)
        index = _read_cache(raw / "index.json")
        cw["facts_status"] = [
            "unmatched" if pd.isna(c) else index.get(str(int(c)), "not_fetched") for c in cw["cik"]
        ]
        rows: list[dict[str, Any]] = []
        for fid, cik in zip(cw["firm_id"], cw["cik"], strict=True):
            path = raw / f"CIK{int(cik):010d}.json" if pd.notna(cik) else None
            if path is None or not path.exists():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            for rec in extract_annual_facts(payload.get("facts") or {}, year_min=self.year_min):
                rows.append({"firm_id": fid, "cik": f"{int(cik):010d}", **rec})
        cw_out = cw.assign(cik=cw["cik"].map(lambda c: None if pd.isna(c) else f"{int(c):010d}"))
        facts = pd.DataFrame(rows)
        if facts.empty:
            facts = pd.DataFrame(columns=["firm_id", "cik", "concept", "taxonomy", "tag", "unit", "period_end", "year"])
        written = [
            write_table_file(cw_out, home.processed / self.outputs[0]),
            write_table_file(facts, home.processed / self.outputs[1]),
        ]
        matched = cw_out[cw_out["cik"].notna()][["firm_id", "cik"]]
        if not matched.empty:
            written.append(upsert_firms(home, matched))
        return written



# --------------------------------------------------------------------------- UK Companies House
CH_API = "https://api.company-information.service.gov.uk"
CH_RA_CODES = frozenset({"RA000585", "RA000586", "RA000587"})  # GLEIF registers: England & Wales, N. Ireland, Scotland
_CH_NUMBER_RE = re.compile(r"^([A-Z]{0,2})(\d{1,8})$")

# concept -> (taxonomy-agnostic) local names of the iXBRL tag, best first. UK FRS 102 accounts have no
# "Assets" element, so total assets are derived as FixedAssets + CurrentAssets when `Assets` is absent.
IXBRL_CONCEPTS: dict[str, tuple[str, ...]] = {
    "total_assets": ("assets",),
    "total_revenue": ("revenue", "turnoverrevenue", "turnover"),
    "net_income": ("profitloss", "profitlossforperiod", "profitforfinancialyear"),
}


def clean_company_number(value: object) -> str | None:
    """A Companies House number: 8 characters, zero-padded when numeric (`SC123456`, `NI012345`, `01833679`)."""
    if value is None or pd.isna(value):
        return None
    m = _CH_NUMBER_RE.match(str(value).strip().upper().replace(" ", ""))
    if not m:
        return None
    prefix, digits = m.groups()
    return f"{prefix}{digits.zfill(8 - len(prefix))}"


def ch_basic_auth(api_key: str) -> str:
    """Companies House uses HTTP Basic with the API key as the user name and an empty password."""
    return "Basic " + base64.b64encode(f"{api_key}:".encode()).decode()


def _local(name: str) -> tuple[str, str]:
    prefix, _, local = name.rpartition(":")
    return prefix.lower(), local.lower()


def _ixbrl_number(tag: Any) -> float | None:
    fmt = str(tag.get("format", "")).lower()
    text = tag.get_text("", strip=True)
    if "zerodash" in fmt or "fixed-zero" in fmt:
        value = 0.0
    else:
        text = text.replace("\xa0", "").replace(" ", "")
        text = text.replace(".", "").replace(",", ".") if "numcommadecimal" in fmt else text.replace(",", "")
        text = re.sub(r"[^\d.]", "", text)
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
    value *= 10 ** int(tag.get("scale", 0) or 0)
    return -abs(value) if tag.get("sign") == "-" else value


def parse_ixbrl_observations(raw: bytes) -> list[dict[str, Any]]:
    """
    Annual, non-dimensional facts from one UK iXBRL accounts document (`xhtml`), current and comparative
    periods alike. Rows: `concept, taxonomy, tag, unit, period_end, value` plus `derived` for
    FixedAssets + CurrentAssets. Facts with a dimension (segment/scenario), a non-annual duration or a
    non-single-currency unit are skipped.
    """
    import warnings

    from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    soup = BeautifulSoup(raw, "lxml")

    contexts: dict[str, tuple[str, str | None]] = {}  # id -> (period_end, period_start or None)
    for ctx in soup.find_all(re.compile(r"^(xbrli:)?context$", re.I)):
        if ctx.find(re.compile(r"^(xbrli:)?(segment|scenario)$", re.I)):
            continue
        end = ctx.find(re.compile(r"^(xbrli:)?(enddate|instant)$", re.I))
        start = ctx.find(re.compile(r"^(xbrli:)?startdate$", re.I))
        if end is None or not ctx.get("id"):
            continue
        contexts[ctx["id"]] = (end.get_text(strip=True), start.get_text(strip=True) if start else None)
    units: dict[str, str] = {}
    for u in soup.find_all(re.compile(r"^(xbrli:)?unit$", re.I)):
        measures = u.find_all(re.compile(r"^(xbrli:)?measure$", re.I))
        if len(measures) == 1 and u.get("id"):
            measure = measures[0].get_text(strip=True)
            if measure.lower().startswith("iso4217:"):
                units[u["id"]] = measure.split(":", 1)[1].upper()

    direct: dict[tuple[str, str, str], dict[str, Any]] = {}  # (concept, period_end, unit) -> best
    parts: dict[tuple[str, str, str], dict[str, float]] = {}
    for tag in soup.find_all(re.compile(r"^(ix:)?nonfraction$", re.I)):
        ctx, unit = contexts.get(str(tag.get("contextref", ""))), units.get(str(tag.get("unitref", "")))
        value = _ixbrl_number(tag)
        if ctx is None or unit is None or value is None:
            continue
        end, start = ctx
        if start and not (350 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 380):
            continue
        taxonomy, local = _local(str(tag.get("name", "")))
        for concept, names in IXBRL_CONCEPTS.items():
            if local in names:
                key = (concept, end, unit)
                rank = names.index(local)
                if key not in direct or rank < direct[key]["_rank"]:
                    direct[key] = {"_rank": rank, "concept": concept, "taxonomy": taxonomy, "tag": str(tag["name"]),
                                   "unit": unit, "period_end": end, "value": value, "derived": False}
        if local in ("fixedassets", "currentassets") and not start:
            parts.setdefault(("total_assets", end, unit), {}).setdefault(local, value)
    for key, p in parts.items():
        if key not in direct and "fixedassets" in p and "currentassets" in p:
            concept, end, unit = key
            direct[key] = {"_rank": 99, "concept": concept, "taxonomy": "derived", "tag": "FixedAssets+CurrentAssets",
                           "unit": unit, "period_end": end, "value": p["fixedassets"] + p["currentassets"], "derived": True}
    return sorted(({k: v for k, v in r.items() if k != "_rank"} for r in direct.values()),
                  key=lambda r: (r["concept"], r["period_end"], r["unit"]))


def aggregate_versions(obs: pd.DataFrame) -> pd.DataFrame:
    """
    Collapse repeated observations of one (firm, concept, period_end, unit) from successive filings into the
    same first/latest layout as `sec_edgar_facts`. Needs `filed`; ties broken by `form`.
    """
    key = ["firm_id", "concept", "period_end", "unit"]
    rows = []
    for k, g in obs.sort_values([*key, "filed", "doc_id"]).groupby(key, sort=True):
        first, last = g.iloc[0], g.iloc[-1]
        rows.append(
            {
                **dict(zip(key, k, strict=True)),
                "year": int(k[2][:4]),
                "taxonomy": last["taxonomy"],
                "tag": last["tag"],
                "derived": bool(last["derived"]),
                "value_first": float(first["value"]),
                "filed_first": first["filed"],
                "form_first": first["form"],
                "value_latest": float(last["value"]),
                "filed_latest": last["filed"],
                "form_latest": last["form"],
                "n_values": int(g["value"].nunique()),
            }
        )
    return pd.DataFrame(rows)


def ch_crosswalk_from_gleif(home: DataHome) -> dict[str, str]:
    """firm_id -> company number, for firms whose GLEIF registry is a Companies House register."""
    path = home.processed / "gleif_lei.parquet"
    if not path.exists():
        return {}
    g = read_table_file(path)
    ok = g["registry_authority_id"].isin(CH_RA_CODES) & g["registry_entity_id"].notna()
    return {str(f): n for f, r in zip(g.loc[ok, "firm_id"], g.loc[ok, "registry_entity_id"], strict=True)
            if (n := clean_company_number(r))}


@register_source
class UKCompaniesHouseAccounts(_RateLimited):
    name = "uk_ch_accounts"
    provider = "UK Companies House public data API and Document API (Open Government Licence v3.0; free key)"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "OGL-3.0"
    attribution = "Contains public sector information licensed under the Open Government Licence v3.0 (Companies House)"
    redistribution = "open"
    tier = "scoped"
    credentials = ("COMPANIES_HOUSE_API_KEY",)
    outputs = ("uk_ch_crosswalk.parquet", "uk_ch_accounts_facts.parquet")
    min_interval = 0.55  # the API allows 600 requests per 5 minutes
    year_min: ClassVar[int] = 2009

    def _dir(self, home: DataHome) -> Path:
        return home.raw(self.name)

    def _get_json(self, url: str, auth: str) -> Any | None:
        self._throttle()
        try:
            return http.get_json(url, timeout=30, headers={"Authorization": auth, "Accept": "application/json"})
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def _resolve(self, uni: pd.DataFrame, home: DataHome, auth: str) -> pd.DataFrame:
        from_gleif = ch_crosswalk_from_gleif(home)
        rows = []
        for _, row in uni.iterrows():
            fid = str(row["firm_id"])
            number = clean_company_number(_text(row, "company_number"))
            match, title, status = ("company_number" if number else "unmatched"), None, None
            if not number and fid in from_gleif:
                number, match = from_gleif[fid], "gleif_registry"
            if not number and (name := _text(row, "name")):
                q = urllib.parse.urlencode({"q": name, "items_per_page": "20"})
                items = (self._get_json(f"{CH_API}/search/companies?{q}", auth) or {}).get("items") or []
                target = normalize_name(name)
                hits = [i for i in items if normalize_name(i.get("title")) == target and i.get("company_number")]
                active = [i for i in hits if i.get("company_status") == "active"] or hits
                numbers = {clean_company_number(i["company_number"]) for i in active}
                if len(numbers) == 1:
                    number, match = numbers.pop(), "name_exact"
                    title, status = active[0].get("title"), active[0].get("company_status")
                else:
                    match = "ambiguous" if numbers else "unmatched"
            rows.append({"firm_id": fid, "company_number": number, "match": match, "ch_title": title, "ch_status": status})
        return pd.DataFrame(rows)

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        auth = ch_basic_auth(self.require(home)["COMPANIES_HOUSE_API_KEY"])
        uni = _universe_rows(self, home)
        raw = self._dir(home)
        written: list[Path] = []
        try:
            cw = self._resolve(uni, home, auth)
            cw_path = raw / "crosswalk.json"
            cw_path.write_text(cw.to_json(orient="records", force_ascii=False), encoding="utf-8")
            written.append(cw_path)
            for number in sorted({n for n in cw["company_number"].dropna()}):
                written.extend(self._fetch_company(raw / number, number, auth, refresh))
        except urllib.error.HTTPError as exc:
            hint = {401: " (check COMPANIES_HOUSE_API_KEY)", 429: " (rate limit: 600 requests per 5 minutes)"}.get(exc.code, "")
            raise SourceUnavailable(f"{self.name}: Companies House HTTP {exc.code}{hint}; re-run to resume") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{self.name}: Companies House request failed ({exc}); re-run to resume") from exc
        return written

    def _fetch_company(self, folder: Path, number: str, auth: str, refresh: bool) -> list[Path]:
        folder.mkdir(parents=True, exist_ok=True)
        files: list[Path] = []
        hist_path = folder / "filing_history.json"
        if refresh or not hist_path.exists():
            items: list[dict[str, Any]] = []
            start = 0
            while True:
                q = urllib.parse.urlencode({"category": "accounts", "items_per_page": 100, "start_index": start})
                page = self._get_json(f"{CH_API}/company/{number}/filing-history?{q}", auth)
                got = (page or {}).get("items") or []
                items.extend(got)
                start += len(got)
                if not got or start >= int((page or {}).get("total_count") or 0):
                    break
            hist_path.write_text(json.dumps(items, indent=1), encoding="utf-8")
        files.append(hist_path)
        for item in json.loads(hist_path.read_text(encoding="utf-8")):
            made_up = (item.get("description_values") or {}).get("made_up_date") or ""
            meta_url = (item.get("links") or {}).get("document_metadata")
            tid = item.get("transaction_id")
            if not (meta_url and tid) or (made_up and int(made_up[:4]) < self.year_min):
                continue
            meta_path, doc_path = folder / f"{tid}.meta.json", folder / f"{tid}.xhtml"
            if refresh or not meta_path.exists():
                meta = self._get_json(meta_url, auth)
                meta_path.write_text(json.dumps(meta or {}, indent=1), encoding="utf-8")
            files.append(meta_path)
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if "application/xhtml+xml" in (meta.get("resources") or {}):
                if refresh or not doc_path.exists():
                    self._throttle()
                    doc_path.write_bytes(
                        http.get_bytes(f"{meta_url}/content", timeout=60,
                                       headers={"Authorization": auth, "Accept": "application/xhtml+xml"})
                    )
                files.append(doc_path)
        return files

    def build(self, home: DataHome) -> list[Path]:
        raw = self._dir(home)
        if not (raw / "crosswalk.json").exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); run with a universe first")
        cw = pd.read_json(raw / "crosswalk.json", orient="records", dtype={"firm_id": str, "company_number": str})
        cw["firm_id"] = cw["firm_id"].astype(str)
        obs: list[dict[str, Any]] = []
        n_filings: dict[str, int] = {}
        n_ixbrl: dict[str, int] = {}
        for fid, number in zip(cw["firm_id"], cw["company_number"], strict=True):
            hist = raw / str(number) / "filing_history.json" if isinstance(number, str) else None
            if hist is None or not hist.exists():
                continue
            for item in json.loads(hist.read_text(encoding="utf-8")):
                made_up = (item.get("description_values") or {}).get("made_up_date") or ""
                if made_up and int(made_up[:4]) < self.year_min:
                    continue
                n_filings[fid] = n_filings.get(fid, 0) + 1
                doc = hist.parent / f"{item.get('transaction_id')}.xhtml"
                if not doc.exists():
                    continue
                n_ixbrl[fid] = n_ixbrl.get(fid, 0) + 1
                for o in parse_ixbrl_observations(doc.read_bytes()):
                    obs.append({"firm_id": fid, **o, "filed": item.get("date"), "form": item.get("type"),
                                "doc_id": item["transaction_id"]})
        # Large listed groups usually file PDF-only accounts; make that gap visible instead of silent.
        has_history = cw["firm_id"].isin(n_filings)
        cw["accounts_filings"] = cw["firm_id"].map(n_filings).astype("Int64").where(has_history, pd.NA)
        cw["ixbrl_documents"] = cw["firm_id"].map(n_ixbrl).fillna(0).astype("Int64").where(has_history, pd.NA)
        facts = aggregate_versions(pd.DataFrame(obs)) if obs else pd.DataFrame(
            columns=["firm_id", "concept", "period_end", "unit", "year"])
        written = [
            write_table_file(cw, home.processed / self.outputs[0]),
            write_table_file(facts, home.processed / self.outputs[1]),
        ]
        matched = cw[cw["company_number"].notna()][["firm_id", "company_number"]]
        if not matched.empty:
            written.append(upsert_firms(home, matched))
        return written


__all__ = ["CONCEPTS", "SECEdgarFacts", "UKCompaniesHouseAccounts", "aggregate_versions", "clean_cik",
           "clean_company_number", "extract_annual_facts", "match_ciks", "parse_ixbrl_observations"]
