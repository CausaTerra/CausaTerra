"""
causaterra.warehouse.wikirate
`wikirate_answers` (`tier="bulk"`, `redistribution="open"`): answers to a chosen list of WikiRate metrics, with the
companies they concern and the identifiers WikiRate holds for them (LEI, ISIN, SEC CIK, Wikidata, OpenCorporates).

**Do not join on these identifiers alone.** Some records carry another firm's LEI, ISIN or CIK (seen in data fetched
2026-12), sometimes as the only record holding it, so a unique match does not show the match is right. Confirm each
link against the company name, and leave a firm unlinked when the two disagree.

WikiRate is a crowd-sourced, openly licensed collection of company sustainability answers (most carry CC BY 4.0;
the licence is stored on every row). The default metric list has two groups, editable without code:

* `assurance`: whether and by whom a company's reported data was externally assured or verified.
* `climate_disclosure`: reported GHG emissions (GRI 305, Commons, GreenDex), science-based and net-zero target
  status (SBTi, Net Zero Tracker). These are third-party compilations, not primary filings: use them to cross-check
  and as a coverage signal, not as the preferred source of emissions.

To add or change metrics, put a `wikirate_metrics.csv` (columns `metric_id`, optional `role`) in the data home's
`reference/` folder; its ids are added to the defaults.

The CC BY label on a row is WikiRate's, not the original publisher's, so every row also carries `license_confidence`:
`sourced` (the answer names a source document), `label_trusted` (Commons and GreenDex: a project decision to rely on
WikiRate's label though the origin is mostly unnamed), `unverified` (no source named, origin untraceable) or
`upstream_restricted` (the designer republishes data under narrower terms: CDP, non-commercial; Net Zero Tracker from
its December 2024 snapshot on, CC BY-NC, while its earlier dated snapshots are CC BY and count as `sourced`). Rows are never dropped: filter on the column before publishing. Designers can be added or
reclassified in `reference/wikirate_designers.csv` (columns `designer`, `confidence`).

The API (https://data.wikirate.org/rest/v1, read-only) needs two credentials: the publishable key
(`WIKIRATE_PUBLISHABLE_KEY`, header `apikey`) and the personal token (`WIKIRATE_API_KEY`, header `x-api-token`, begins
with `wr_`). Neither is ever written to disk or put in a message.

Fetching is incremental. One cheap request per metric returns the metric's answer count and latest `updated_at`; a
metric is downloaded again only when either changed (or with `refresh`). Pages are saved as they arrive. A rate limit
(HTTP 429) or any other HTTP or network error stops the run at once, with no retry, and the next run resumes from the
saved page. Each row records its fetch date.
"""

from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
from datetime import date
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited

API = "https://data.wikirate.org/rest/v1"
PAGE = 1000  # the API returns at most 1,000 rows per request

DEFAULT_METRICS: dict[int, str] = {
    # assurance and verification
    21473107: "assurance",  # Assurance provider (Wikirate International)
    21473117: "assurance",  # Level of assurance (Wikirate International)
    46686: "assurance",  # Environmental figures audited (Newsweek)
    6519905: "assurance",  # Independent verification of published GHG emissions, category (Eticonsum)
    6519911: "assurance",  # the same, numeric score
    # climate disclosure and targets
    826615: "climate_disclosure",  # GRI 305-1 direct (Scope 1) emissions
    826629: "climate_disclosure",  # GRI 305-2 indirect (Scope 2) emissions
    849642: "climate_disclosure",  # GRI 305-3 other indirect (Scope 3) emissions
    3430748: "climate_disclosure",  # Commons: Scope 1
    3431550: "climate_disclosure",  # Commons: Scope 2
    3432335: "climate_disclosure",  # Commons: Scope 1 and 2 combined
    5306839: "climate_disclosure",  # Commons: Scope 1, 2 and 3 combined
    19822855: "climate_disclosure",  # GreenDex: Scope 1
    19822878: "climate_disclosure",  # GreenDex: Scope 2
    22338473: "climate_disclosure",  # GreenDex: Scope 3
    24658516: "climate_disclosure",  # SBTi: net zero status
    6321616: "climate_disclosure",  # SBTi: science based targets status
    14311975: "climate_disclosure",  # Net Zero Tracker: Scope 1
    14311983: "climate_disclosure",  # Net Zero Tracker: Scope 2
    14311991: "climate_disclosure",  # Net Zero Tracker: Scope 3
}
# Designers whose WikiRate answers re-publish data under narrower terms than the CC BY 4.0 label WikiRate puts on them
# (checked 2026-12-15): Net Zero Tracker data is CC BY-NC 4.0 upstream; CDP data is licensed to its users for
# non-commercial use only. Add more in `reference/wikirate_designers.csv` (columns `designer`, `confidence`).
DESIGNER_RULES: dict[str, str] = {"net zero tracker": "upstream_restricted", "cdp": "upstream_restricted",
                                  # Decision 2026-12-16: rely on WikiRate's CC BY label although almost no answer names a source.
                                  "commons": "label_trusted", "greendex": "label_trusted"}
# Net Zero Tracker: CC BY up to 2 Dec 2024, CC BY-NC from 3 Dec 2024 (zerotracker.net/data-terms-of-use, read 2026-12-16).
# WikiRate names the snapshot as "Net Zero Tracker Dataset MM/YYYY snapshot". A "12/2024" snapshot may be the legacy
# 2 Dec release, but the month alone cannot show it, so it stays restricted.
_NZT_SNAPSHOT = re.compile(r"Net Zero Tracker Dataset (\d{2})/(\d{4}) snapshot", re.IGNORECASE)
NZT_NC_FROM = (2024, 12)  # (year, month) of the first snapshot month that may be CC BY-NC
CONFIDENCE_VALUES = ("sourced", "label_trusted", "unverified", "upstream_restricted")
ANSWER_COLS ="id,company_id,company,metric_id,metric_name,metric_designer,value,value_numeric,unit,value_type,year,sources,license,updated_at"
COMPANY_COLS = "id,name,headquarters,company_identifiers,website,updated_at"
METRIC_COLS = "id,metric_name,metric_designer,question,metric_type,value_type,unit,range,assessment_type,updated_at"


def _as_list(v: Any) -> list[str]:
    if v is None:
        return []
    return [str(x) for x in (v if isinstance(v, list) else [v]) if x not in (None, "")]


def parse_identifiers(raw: Any) -> dict[str, Any]:
    """
    Flatten a WikiRate `company_identifiers` object into identifier columns named as in the spine.

    The values are copied as WikiRate holds them, without validation, and can belong to another firm (see the module
    docstring). Nothing in the spine reads them.
    """
    ids = raw if isinstance(raw, dict) else {}
    cik = _as_list(ids.get("sec_central_index_key"))
    lei = _as_list(ids.get("legal_entity_identifier"))
    known = {"sec_central_index_key", "legal_entity_identifier", "international_security_identification_number", "wikidata", "open_corporates_id"}
    return {
        "lei": lei[0].upper() if lei else None,
        "isin": "|".join(sorted({i.upper() for i in _as_list(ids.get("international_security_identification_number"))})) or None,
        "cik": cik[0].zfill(10) if cik and cik[0].isdigit() else None,  # same 10-digit form as firms.cik
        "wikidata": (_as_list(ids.get("wikidata")) or [None])[0],
        "open_corporates_id": (_as_list(ids.get("open_corporates_id")) or [None])[0],
        "other_identifiers": json.dumps({k: v for k, v in ids.items() if k not in known}, sort_keys=True) if set(ids) - known else None,
    }


def licence_confidence(designer: Any, source_names: str | None, rules: dict[str, str] | None = None) -> str:
    """
    How far the row's CC BY label can be trusted for redistribution (WikiRate's label covers its own hosting, not the
    terms of whatever the answer was compiled from):

    * `upstream_restricted`: the metric designer republishes data whose own terms are narrower (DESIGNER_RULES).
    * `label_trusted`: the designer is one whose CC BY label the project has chosen to rely on although its answers mostly
      name no source (Commons, GreenDex). The origin is not verified; this records the decision, not a finding.
    * `unverified`: the answer names no source, so its origin cannot be traced.
    * `sourced`: the answer names at least one source document (usually the company's own report).

    `rules` (designer -> confidence, case-insensitive) overrides and extends DESIGNER_RULES.
    """
    key = " ".join(str(designer or "").split()).lower()
    if (rules or {}).get(key):
        return rules[key]
    if key == "net zero tracker" and _legacy_nzt_only(source_names):
        return "sourced"
    forced = DESIGNER_RULES.get(key)
    if forced:
        return forced
    return "sourced" if source_names else "unverified"


def _legacy_nzt_only(source_names: str | None) -> bool:
    """True when every named source is a Net Zero Tracker dataset snapshot dated before December 2024 (released under CC BY)."""
    names = [s.strip() for s in str(source_names or "").split(";") if s.strip()]
    if not names:
        return False
    for n in names:
        m = _NZT_SNAPSHOT.fullmatch(n)
        if not m or (int(m.group(2)), int(m.group(1))) >= NZT_NC_FROM:
            return False
    return True


def flatten_answer(a: dict[str, Any], role: str, fetched: str, rules: dict[str, str] | None = None) -> dict[str, Any]:
    lic = a.get("license") if isinstance(a.get("license"), dict) else {}
    srcs = a.get("sources") if isinstance(a.get("sources"), list) else []
    names = "; ".join(str(s.get("name")) for s in srcs if isinstance(s, dict) and s.get("name")) or None
    return {
        "answer_id": int(a["id"]),
        "company_id": int(a["company_id"]),
        "metric_id": int(a["metric_id"]),
        "metric_name": " ".join(str(a.get("metric_name") or "").split()),
        "metric_designer": a.get("metric_designer"),
        "role": role,
        "year": int(a["year"]) if a.get("year") not in (None, "") else None,
        "value": a.get("value"),
        "value_numeric": float(a["value_numeric"]) if a.get("value_numeric") not in (None, "") else None,
        "unit": a.get("unit"),
        "value_type": a.get("value_type"),
        "license_name": lic.get("name"),
        "license_abbreviation": lic.get("abbreviation"),
        "source_names": names,
        "license_confidence": licence_confidence(a.get("metric_designer"), names, rules),
        "updated_at": a.get("updated_at"),
        "fetched": fetched,
    }


@register_source
class WikiRateAnswers(_RateLimited):
    name = "wikirate_answers"
    provider = "WikiRate REST API v1, data.wikirate.org (Wikirate International e.V.)"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "CC BY 4.0 per answer (the licence is stored on every row)"
    attribution = "WikiRate and the metric designer (columns metric_designer, source_names); CC BY 4.0"
    redistribution = "open"
    tier = "bulk"
    credentials = ("WIKIRATE_API_KEY", "WIKIRATE_PUBLISHABLE_KEY")
    outputs = ("wikirate_answers.parquet", "wikirate_companies.parquet", "wikirate_metrics.parquet")
    min_interval = 0.5
    company_chunk: ClassVar[int] = 100
    save_every: ClassVar[int] = 1

    # ---- helpers -------------------------------------------------------------------------------------------
    def _dir(self, home: DataHome) -> Path:
        return home.raw(self.name)

    def metric_roles(self, home: DataHome) -> dict[int, str]:
        roles = dict(DEFAULT_METRICS)
        extra = home.reference / "wikirate_metrics.csv"
        if extra.exists():
            df = pd.read_csv(extra, dtype=str)
            if "metric_id" not in df.columns:
                raise SourceUnavailable(f"{self.name}: {extra} needs a metric_id column")
            for _, r in df.iterrows():
                role = r.get("role")
                roles[int(r["metric_id"])] = role if isinstance(role, str) and role else "user"
        return roles

    def _get(self, creds: dict[str, str], table: str, params: dict[str, str], saved: str, *, count: bool = False) -> tuple[Any, dict[str, str]]:
        """One request, no retry: any failure stops the run (`SourceUnavailable`); `saved` says what is kept."""
        self._throttle()
        headers = {"apikey": creds["WIKIRATE_PUBLISHABLE_KEY"], "x-api-token": creds["WIKIRATE_API_KEY"],
                   "Accept-Profile": "api", "Accept": "application/json"}
        if count:
            headers["Prefer"] = "count=exact"
        url = f"{API}/{table}?{urllib.parse.urlencode(params, safe='(),.*:')}"
        try:
            body, hdr = http.get_with_headers(url, timeout=120, headers=headers)
        except urllib.error.HTTPError as exc:
            hint = {429: "rate limited", 402: "payment or quota required", 401: "check WIKIRATE_API_KEY and WIKIRATE_PUBLISHABLE_KEY", 403: "check both keys"}.get(exc.code, "server error")
            raise SourceUnavailable(f"{self.name}: HTTP {exc.code} ({hint}); stopped, {saved}; re-run to resume") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}); stopped, {saved}; re-run to resume") from exc
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise SourceUnavailable(f"{self.name}: non-JSON response (blocked or changed API); stopped, {saved}; re-run to resume") from exc
        if not isinstance(payload, list):
            raise SourceUnavailable(f"{self.name}: unexpected response shape; stopped, {saved}; re-run to resume")
        return payload, hdr

    @staticmethod
    def _write_gz(path: Path, obj: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(gzip.compress(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8"), mtime=0))
        tmp.replace(path)

    @staticmethod
    def _read_gz(path: Path) -> Any:
        return json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))

    @staticmethod
    def _load_state(raw: Path) -> dict[str, Any]:
        p = raw / "state.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"metrics": {}}

    @staticmethod
    def _save_state(raw: Path, state: dict[str, Any]) -> None:
        raw.mkdir(parents=True, exist_ok=True)
        p = raw / "state.json"
        tmp = p.with_name("state.json.part")
        tmp.write_text(json.dumps(state, sort_keys=True, indent=1), encoding="utf-8")
        tmp.replace(p)

    def designer_rules(self, home: DataHome) -> dict[str, str]:
        """Optional `reference/wikirate_designers.csv` (`designer`, `confidence`): extends or overrides DESIGNER_RULES."""
        path = home.reference / "wikirate_designers.csv"
        if not path.exists():
            return {}
        df = pd.read_csv(path, dtype=str)
        if not {"designer", "confidence"} <= set(df.columns):
            raise SourceUnavailable(f"{self.name}: {path} needs designer and confidence columns")
        bad = sorted(set(df["confidence"].dropna()) - set(CONFIDENCE_VALUES))
        if bad:
            raise SourceUnavailable(f"{self.name}: {path} has unknown confidence {bad}; use one of {list(CONFIDENCE_VALUES)}")
        return {" ".join(str(d).split()).lower(): c for d, c in zip(df["designer"], df["confidence"], strict=True) if isinstance(d, str) and isinstance(c, str)}

    # ---- fetch ---------------------------------------------------------------------------------------------
    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        creds = self.require(home)
        roles = self.metric_roles(home)
        raw = self._dir(home)
        state = self._load_state(raw)
        today = date.today().isoformat()
        written: list[Path] = []
        pages = 0
        try:
            # Metric descriptions (one request).
            mids = ",".join(str(m) for m in sorted(roles))
            metrics, _ = self._get(creds, "v1_metrics", {"select": METRIC_COLS, "id": f"in.({mids})", "limit": str(PAGE)}, "no pages saved yet")
            self._write_gz(raw / "metrics.json.gz", metrics)
            written.append(raw / "metrics.json.gz")

            # Answers, metric by metric: probe, then page.
            for mid in sorted(roles):
                key = str(mid)
                probe, hdr = self._get(creds, "v1_answers", {"select": "updated_at", "metric_id": f"eq.{mid}", "order": "updated_at.desc", "limit": "1"},
                                       f"{pages} pages saved", count=True)
                rng = hdr.get("content-range", "")
                if "/" not in rng or not rng.rsplit("/", 1)[1].isdigit():
                    raise SourceUnavailable(f"{self.name}: no row count in the response for metric {mid}; stopped, {pages} pages saved; re-run to resume")
                total, newest = int(rng.rsplit("/", 1)[1]), (probe[0]["updated_at"] if probe else None)
                st = state["metrics"].get(key, {})
                unchanged = st.get("count") == total and st.get("max_updated") == newest
                if unchanged and st.get("complete") and not refresh:
                    written += [raw / "answers" / f"{mid}_{o:08d}.json.gz" for o in range(0, total, PAGE)]
                    continue
                if not unchanged or refresh:
                    st = {"count": total, "max_updated": newest, "complete": False, "next_offset": 0}
                while st["next_offset"] < total:
                    off = st["next_offset"]
                    rows, _ = self._get(creds, "v1_answers", {"select": ANSWER_COLS, "metric_id": f"eq.{mid}", "order": "id", "limit": str(PAGE), "offset": str(off)},
                                        f"{pages} pages saved", count=False)
                    path = raw / "answers" / f"{mid}_{off:08d}.json.gz"
                    self._write_gz(path, rows)
                    written.append(path)
                    pages += 1
                    st["next_offset"] = off + PAGE if rows else total  # an empty page: rows were deleted since the probe
                    state["metrics"][key] = st
                    if pages % self.save_every == 0:
                        self._save_state(raw, state)
                st["complete"], st["fetched"] = True, today
                state["metrics"][key] = st
                self._save_state(raw, state)

            # Companies named in the answers that are not cached yet.
            cache_path = raw / "companies.json.gz"
            companies: dict[str, Any] = {} if refresh or not cache_path.exists() else self._read_gz(cache_path)
            need = sorted({str(r["company_id"]) for _, rows in self._iter_pages(raw, roles, state) for r in rows} - set(companies), key=int)
            for i in range(0, len(need), self.company_chunk):
                chunk = need[i : i + self.company_chunk]
                rows, _ = self._get(creds, "v1_companies", {"select": COMPANY_COLS, "id": f"in.({','.join(chunk)})", "limit": str(PAGE)},
                                    f"{pages} pages and {len(companies)} companies saved")
                for r in rows:
                    companies[str(r["id"])] = r
                self._write_gz(cache_path, companies)
            if cache_path.exists():
                written.append(cache_path)
        finally:
            self._save_state(raw, state)
        written.append(raw / "state.json")
        return written

    @staticmethod
    def _iter_pages(raw: Path, roles: dict[int, str], state: dict[str, Any]):
        for mid in sorted(roles):
            st = state["metrics"].get(str(mid), {})
            for off in range(0, int(st.get("count", 0)), PAGE):
                path = raw / "answers" / f"{mid}_{off:08d}.json.gz"
                if path.exists():
                    yield mid, WikiRateAnswers._read_gz(path)

    # ---- build ---------------------------------------------------------------------------------------------
    def build(self, home: DataHome) -> list[Path]:
        raw = self._dir(home)
        if not (raw / "state.json").exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); fetch first")
        roles = self.metric_roles(home)
        state = self._load_state(raw)
        rules = self.designer_rules(home)
        rows = []
        for mid, page in self._iter_pages(raw, roles, state):
            fetched = state["metrics"][str(mid)].get("fetched") or ""
            rows += [flatten_answer(a, roles[mid], fetched, rules) for a in page]
        answers = pd.DataFrame(rows).drop_duplicates("answer_id") if rows else pd.DataFrame(columns=["answer_id", "company_id", "metric_id"])

        comp_path = raw / "companies.json.gz"
        comp = self._read_gz(comp_path) if comp_path.exists() else {}
        crow = []
        for cid, r in comp.items():
            hq = r.get("headquarters") if isinstance(r.get("headquarters"), dict) else {}
            crow.append({"company_id": int(cid), "name": r.get("name"), "hq_country_iso2": hq.get("country_code"), "website": r.get("website"),
                         **parse_identifiers(r.get("company_identifiers")), "updated_at": r.get("updated_at")})
        companies = pd.DataFrame(crow, columns=["company_id", "name", "hq_country_iso2", "website", "lei", "isin", "cik", "wikidata",
                                                "open_corporates_id", "other_identifiers", "updated_at"])
        if len(answers):
            companies["n_answers"] = companies["company_id"].map(answers.groupby("company_id").size()).fillna(0).astype(int)

        mpath = raw / "metrics.json.gz"
        meta = pd.DataFrame(self._read_gz(mpath) if mpath.exists() else []).rename(columns={"id": "metric_id", "metric_name": "name"})
        if len(meta):
            meta["metric_id"] = meta["metric_id"].astype(int)
            meta["role"] = meta["metric_id"].map(roles)
            meta["n_answers"] = meta["metric_id"].map(answers.groupby("metric_id").size() if len(answers) else {}).fillna(0).astype(int)
            meta["name"] = meta["name"].map(lambda s: " ".join(str(s).split()))
        return [
            write_table_file(answers, home.processed / self.outputs[0]),
            write_table_file(companies, home.processed / self.outputs[1]),
            write_table_file(meta, home.processed / self.outputs[2]),
        ]


__all__ = ["CONFIDENCE_VALUES", "DEFAULT_METRICS", "DESIGNER_RULES", "WikiRateAnswers", "flatten_answer", "licence_confidence", "parse_identifiers"]
