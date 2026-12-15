"""
causaterra.warehouse.dart
`kr_dart_financials` (`tier="bulk"`, `redistribution="fetch_only"`): Korean annual financial statements from the Financial Supervisory
Service's Open DART API (opendart.fss.or.kr), for listed companies: the key accounts (assets, liabilities, equity, revenue, operating
income, net income) of each annual business report, with the current and the two previous years that each report carries.

Needs your own `DART_API_KEY` (free: register at opendart.fss.or.kr, "인증키 신청"; CausaTerra does not create accounts). The terms (opendart.fss.or.kr/intro/terms.do, read
2026-12-16) allow free use by individuals, companies and institutions, give each member one key that must not be shared with third
parties (articles 19-2 and 19-5), set a usage quota published on the site (article 10-4; the API answers status 020 above about
20,000 requests a day), reserve the copyright of the service and its programs to the FSS, and leave other copyright questions to the
copyright and Public Data Acts (article 16). They give no explicit redistribution grant and the FSS does not guarantee the figures
(article 23), which are the filers' own. The source is therefore `fetch_only` until that is settled with the FSS.

Requests (all GET, key as `crtfc_key`):
1. `corpCode.xml`: a ZIP with one XML file listing every corporation: `corp_code`, name, English name, `stock_code` (6 digits, listed
   companies only), `modify_date`. One request.
2. `fnlttMultiAcnt.json?corp_code=<up to 100 codes>&bsns_year=<year>&reprt_code=11011`: the key accounts of the annual report, for up to
   100 companies at once (the API's own limit, status 021 above it). Companies without a report for the year are simply absent. About 40
   requests a year for the ~3,900 listed companies; `first_year` is 2015, the first year the API serves.

The companies are the listed ones (`stock_code` present). With a universe, only those whose 6-digit stock code appears in it (a `stock_code`
column, or a `ticker` such as `005930.KS`) or whose `corp_code` is named. The universe is optional.

Stopping and resuming: each (year, batch) answer is saved as it arrives, one file each. Any HTTP error, a network failure, or an API
status other than 000 and 013 (no data) stops the run at once, without retrying, with what is saved kept; a re-run asks only for what
is missing. Messages carry the HTTP status or the API status code, never the URL.

Output tables: `kr_dart_corporations.parquet` (the corporation list), `kr_dart_facts.parquet` (every account row as received, long form,
amounts as numbers) and `kr_dart_firm_years.parquet` (one row per company, fiscal year and basis: consolidated statements when the
company has them, else separate ones; `*_first` is the figure in the earliest filing that carries that fiscal year and `*_latest` the figure in the
most recent one, ordered by receipt number, which starts with the filing date, so restatements and amended reports show). The account names are matched exactly against `ACCOUNT_ALIASES`; accounts with other names stay in
the facts table only. KRW, as reported (not thousands).

Run live 2026-12-16 for four large firms (see docs/DEVELOPMENT_RECORD.md). Limits seen there: the API serves only the current version of each year's report, so
the original text of an amended report is not available and `*_first` means the earliest filing still served; and some firms have no net-income line in the key
accounts for some years (Hyundai Motor 2018 to 2020 show only pre-tax and comprehensive income), which are not substituted. Full statements would fill such gaps.
The corporation list download is slow (about 4 minutes in that run).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited

API = "https://opendart.fss.or.kr/api"
FIRST_YEAR = 2015
BATCH = 100
ANNUAL = "11011"
STOP_MESSAGES = {
    "010": "the key is not registered", "011": "the key is suspended", "012": "this IP address is not allowed for the key",
    "020": "request limit exceeded for today", "021": "too many companies in one request", "100": "a request field was rejected",
    "101": "improper access", "800": "the service is down for maintenance", "900": "undefined error", "901": "the key's account has expired",
}
ACCOUNT_ALIASES = {
    "assets": ("자산총계",),
    "liabilities": ("부채총계",),
    "equity": ("자본총계",),
    "revenue": ("매출액", "수익(매출액)", "영업수익"),
    "operating_income": ("영업이익", "영업이익(손실)"),
    "net_income": ("당기순이익", "당기순이익(손실)", "연결당기순이익", "분기순이익", "반기순이익"),
}
TERMS = (("thstrm", "current", 0), ("frmtrm", "previous", 1), ("bfefrmtrm", "before_previous", 2))
FACT_COLUMNS = ["corp_code", "stock_code", "bsns_year", "reprt_code", "rcept_no", "fs_div", "sj_div", "account_nm", "term", "fiscal_year", "term_name", "term_date", "amount", "currency", "ord"]
CORP_COLUMNS = ["corp_code", "corp_name", "corp_eng_name", "stock_code", "modify_date", "listed"]


def parse_amount(value: object) -> float | None:
    """`"9,999,999,999"` -> 9999999999.0; `"-"`, empty and other text -> None. Parentheses or a leading minus mean negative."""
    if value is None:
        return None
    s = str(value).strip().replace(",", "")
    if not s or s in {"-", "--"}:
        return None
    neg = (s.startswith("(") and s.endswith(")")) or s.startswith("-")
    s = s.strip("()-").strip()
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def parse_corp_zip(content: bytes) -> pd.DataFrame:
    """The corporation list from `corpCode.xml`'s ZIP."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            name = next(n for n in zf.namelist() if n.lower().endswith(".xml"))
            root = ET.fromstring(zf.read(name))
    except (zipfile.BadZipFile, StopIteration, ET.ParseError):
        raise ValueError("not the corporation ZIP") from None
    rows = []
    for el in root.iter("list"):
        g = lambda tag: (el.findtext(tag) or "").strip()  # noqa: E731
        rows.append({"corp_code": g("corp_code").zfill(8), "corp_name": g("corp_name"), "corp_eng_name": g("corp_eng_name"),
                     "stock_code": g("stock_code") or None, "modify_date": g("modify_date") or None})
    df = pd.DataFrame(rows, columns=CORP_COLUMNS[:-1])
    df["listed"] = df["stock_code"].notna()
    return df


def api_status(body: bytes) -> tuple[str | None, dict | None]:
    """`(status, parsed JSON)` of an API answer; `(None, None)` when it is not JSON (corpCode errors come as XML)."""
    try:
        data = json.loads(body.decode("utf-8"))
        return str(data.get("status")), data
    except (ValueError, AttributeError, UnicodeDecodeError):
        m = re.search(rb"<status>(\d{3})</status>", body)
        return (m.group(1).decode(), None) if m else (None, None)


def facts_from_answer(data: dict) -> list[dict]:
    rows = []
    for r in data.get("list") or []:
        year = int(r["bsns_year"])
        for prefix, term, back in TERMS:
            name, amount = r.get(f"{prefix}_nm"), r.get(f"{prefix}_amount")
            if amount is None and name is None:
                continue  # `bfefrmtrm_*` is only present in annual reports
            rows.append({"corp_code": str(r["corp_code"]).zfill(8) if r.get("corp_code") else None, "stock_code": r.get("stock_code") or None,
                         "bsns_year": year, "reprt_code": r.get("reprt_code"), "rcept_no": r.get("rcept_no"), "fs_div": r.get("fs_div"), "sj_div": r.get("sj_div"),
                         "account_nm": (r.get("account_nm") or "").strip(), "term": term, "fiscal_year": year - back, "term_name": name,
                         "term_date": r.get(f"{prefix}_dt"), "amount": parse_amount(amount), "currency": r.get("currency"),
                         "ord": pd.to_numeric(r.get("ord"), errors="coerce")})
    return rows


def firm_years(facts: pd.DataFrame) -> pd.DataFrame:
    """One row per corp, fiscal year and basis (CFS preferred) with the key accounts from the earliest and from the most recent filing that carries the year (receipt-number order)."""
    cols = ["corp_code", "stock_code", "fiscal_year", "basis"]
    out_cols = cols + [f"{k}_{s}" for k in ACCOUNT_ALIASES for s in ("first", "latest")] + ["currency", "rcept_no_first", "rcept_no_latest"]
    if facts.empty:
        return pd.DataFrame(columns=out_cols)
    alias = {n: k for k, names in ACCOUNT_ALIASES.items() for n in names}
    f = facts.assign(key=facts["account_nm"].map(lambda n: alias.get(re.sub(r"\s+", "", n))))
    f = f[f["key"].notna() & f["amount"].notna() & f["fs_div"].isin(["CFS", "OFS"])]
    if f.empty:
        return pd.DataFrame(columns=out_cols)
    have_cfs = f[f.fs_div == "CFS"][["corp_code", "fiscal_year"]].drop_duplicates().assign(_cfs=True)
    f = f.merge(have_cfs, on=["corp_code", "fiscal_year"], how="left")
    f = f[(f.fs_div == "CFS") | f["_cfs"].isna()].rename(columns={"fs_div": "basis"})  # separate statements only when no consolidated ones
    f = f.sort_values(["corp_code", "fiscal_year", "key", "rcept_no"])  # receipt numbers start with the filing date
    rows = []
    for (cc, fy, basis), g in f.groupby(["corp_code", "fiscal_year", "basis"], sort=True):
        row = {"corp_code": cc, "stock_code": g["stock_code"].dropna().iloc[0] if g["stock_code"].notna().any() else None, "fiscal_year": int(fy), "basis": basis,
               "currency": g["currency"].dropna().iloc[0] if g["currency"].notna().any() else None}
        for k in ACCOUNT_ALIASES:
            gk = g[g.key == k]
            if gk.empty:
                row[f"{k}_first"] = row[f"{k}_latest"] = None
                continue
            row[f"{k}_first"] = float(gk.iloc[0].amount)  # the earliest filing that carries this year
            row[f"{k}_latest"] = float(gk.iloc[-1].amount)  # the most recent filing (an amended report counts)
        row["rcept_no_first"], row["rcept_no_latest"] = g["rcept_no"].min(), g["rcept_no"].max()
        rows.append(row)
    return pd.DataFrame(rows, columns=out_cols)


@register_source
class KRDartFinancials(_RateLimited):
    name = "kr_dart_financials"
    provider = "Financial Supervisory Service (Korea), Open DART"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "Open DART terms of use (read 2026-12-16): free with your own key; no explicit redistribution grant"
    attribution = "Financial Supervisory Service (Korea), Open DART (opendart.fss.or.kr); figures are the filers' own"
    redistribution = "fetch_only"
    tier = "bulk"
    credentials = ("DART_API_KEY",)
    outputs = ("kr_dart_corporations.parquet", "kr_dart_facts.parquet", "kr_dart_firm_years.parquet")
    min_interval = 0.5
    first_year = FIRST_YEAR
    report_codes = (ANNUAL,)

    def last_year(self) -> int:
        return date.today().year - 1

    # -- requests
    def _get(self, endpoint: str, params: dict[str, object], key: str) -> bytes:
        self._throttle()
        url = f"{API}/{endpoint}?{urllib.parse.urlencode({'crtfc_key': key, **params})}"
        try:
            return http.get_bytes(url, timeout=120)
        except urllib.error.HTTPError as exc:
            raise SourceUnavailable(f"{self.name}: HTTP {exc.code}; stopped, saved parts kept; re-run to resume") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}); stopped, saved parts kept; re-run to resume") from None

    def _stop(self, status: str | None) -> SourceUnavailable:
        why = STOP_MESSAGES.get(status or "", "unexpected answer")
        return SourceUnavailable(f"{self.name}: DART status {status or '?'}: {why}; stopped, saved parts kept" + ("; set DART_API_KEY (your own key from opendart.fss.or.kr)" if status in ("010", "011") else ""))

    def _corporations(self, home: DataHome, key: str, refresh: bool) -> pd.DataFrame:
        raw = home.raw(self.name)
        dest = raw / "corpCode.zip"
        if refresh or not dest.exists():
            body = self._get("corpCode.xml", {}, key)
            try:
                parse_corp_zip(body)
            except ValueError:
                raise self._stop(api_status(body)[0]) from None
            raw.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(body)
            tmp.replace(dest)
        return parse_corp_zip(dest.read_bytes())

    def _selected(self, corps: pd.DataFrame, home: DataHome) -> list[str]:
        listed = corps[corps["listed"]]
        uni = self.target_universe(home)
        if uni is not None and not uni.empty:
            stock = set()
            for col in ("stock_code", "ticker"):
                if col in uni.columns:
                    stock |= {m.group(1) for v in uni[col].dropna().astype(str) if (m := re.match(r"^(\d{6})(?:\.[A-Za-z]+)?$", v.strip()))}
            codes = set(uni["corp_code"].dropna().astype(str).str.zfill(8)) if "corp_code" in uni.columns else set()
            listed = listed[listed["stock_code"].isin(stock) | listed["corp_code"].isin(codes)]
        return sorted(listed["corp_code"])

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        key = self.require(home)["DART_API_KEY"]
        corps = self._corporations(home, key, refresh)
        codes = self._selected(corps, home)
        if not codes:
            raise SourceUnavailable(f"{self.name}: no listed company matches the universe")
        raw = home.raw(self.name)
        written = [raw / "corpCode.zip"]
        for year in range(self.first_year, self.last_year() + 1):
            for code in self.report_codes:
                for i in range(0, len(codes), BATCH):
                    batch = codes[i:i + BATCH]
                    tag = hashlib.sha1(",".join(batch).encode()).hexdigest()[:10]
                    dest = raw / f"{year}_{code}_{tag}.json.gz"
                    if dest.exists() and not refresh:
                        written.append(dest)
                        continue
                    body = self._get("fnlttMultiAcnt.json", {"corp_code": ",".join(batch), "bsns_year": year, "reprt_code": code}, key)
                    status, data = api_status(body)
                    if status == "013":
                        data = {"status": "013", "list": []}  # no report for any of these companies that year
                    elif status != "000" or data is None:
                        raise self._stop(status)
                    tmp = dest.with_name(dest.name + ".part")
                    tmp.write_bytes(gzip.compress(json.dumps({"corp_codes": batch, **data}).encode("utf-8"), mtime=0))
                    tmp.replace(dest)
                    written.append(dest)
        return written

    def build(self, home: DataHome) -> list[Path]:
        raw = home.raw(self.name)
        if not (raw / "corpCode.zip").exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); fetch first")
        corps = parse_corp_zip((raw / "corpCode.zip").read_bytes())
        rows: list[dict] = []
        for path in sorted(raw.glob("*_*_*.json.gz")):
            rows += facts_from_answer(json.loads(gzip.decompress(path.read_bytes()).decode("utf-8")))
        facts = pd.DataFrame(rows, columns=FACT_COLUMNS).drop_duplicates(["corp_code", "rcept_no", "fs_div", "sj_div", "account_nm", "term", "ord"], keep="last")
        return [write_table_file(corps, home.processed / self.outputs[0]), write_table_file(facts.reset_index(drop=True), home.processed / self.outputs[1]),
                write_table_file(firm_years(facts), home.processed / self.outputs[2])]


__all__ = ["ACCOUNT_ALIASES", "KRDartFinancials", "facts_from_answer", "firm_years", "parse_amount", "parse_corp_zip"]
