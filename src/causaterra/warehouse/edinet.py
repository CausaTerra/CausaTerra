"""
causaterra.warehouse.edinet
`jp_edinet_summary` (`tier="scoped"`, `redistribution="fetch_only"`): Japanese annual securities reports (Yuho)
from EDINET, read through the "Summary of Business Results" section, which carries five fiscal years of total
assets, revenue and net income per filing.

EDINET has no per-company search, only a list of every filing per day, so the source works in two phases:

1. DAY ARCHIVE (independent of the universe). Every business day from `start_date` to yesterday is listed once;
   the exact response is stored gzip-compressed under `raw/jp_edinet_summary/days/`. A day is covered once its file
   exists, so later runs ask only for days that are missing. The Yuho entries of every day are kept in a compact
   filing index (`state.json`), so a different universe later reuses the archive without a single new request.
2. DOCUMENTS (for the firms in the universe). Each matched Yuho / amended Yuho ZIP is downloaded once. Only the
   verbatim summary and header members are kept (`raw/.../docs/<docID>.zip`); the SHA-256 of the full download
   is recorded in `state.json`.

Stopping and resuming. Every day list and document is saved the moment it arrives and the state file is rewritten
at the end of the run and after each batch. A rate limit (HTTP 429), any other HTTP error, or a network failure
stops the run at once, without sleeping or retrying, with everything already fetched kept; the next run resumes
from what is on disk.

Credentials: `FELO_API_KEY` (third-party beta wrapper, Bearer token) is used if set, else `EDINET_API_KEY` (the
official FSA API, `Ocp-Apim-Subscription-Key`). The key is only sent as a request header and is never written to
disk or put in a message. The two backends serve the same documents.

Firms are linked by the universe's `edinet_code`, else `sec_code`, else a Japanese ticker (`7203.T`, `285A.T`);
a security code shared by two EDINET codes is reported `ambiguous`. Names are not matched.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import urllib.error
import urllib.parse
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited, _text, _universe_rows

FELO_BASE = "https://openapi.felo.ai/v1/beta/edinet"
EDINET_BASE = "https://api.edinet-fsa.go.jp/api/v2"
DOC_TYPES = {"120": "yuho", "130": "yuho_amended"}  # annual securities report, and its amendment

# concept -> ((element local name, accounting basis), ...) in priority order. Element names are the EDINET taxonomy's
# "...SummaryOfBusinessResults" items; the first one present for a period is used.
CONCEPTS: dict[str, tuple[tuple[str, str], ...]] = {
    "total_assets": (
        ("TotalAssetsSummaryOfBusinessResults", "jgaap"),
        ("TotalAssetsIFRSSummaryOfBusinessResults", "ifrs"),
        ("TotalAssetsUSGAAPSummaryOfBusinessResults", "usgaap"),
    ),
    "total_revenue": (
        ("NetSalesSummaryOfBusinessResults", "jgaap"),
        ("OperatingRevenue1SummaryOfBusinessResults", "jgaap"),
        ("OperatingRevenue2SummaryOfBusinessResults", "jgaap"),
        ("RevenueIFRSSummaryOfBusinessResults", "ifrs"),
        ("RevenuesUSGAAPSummaryOfBusinessResults", "usgaap"),
    ),
    "net_income": (
        ("ProfitLossAttributableToOwnersOfParentSummaryOfBusinessResults", "jgaap"),
        ("ProfitLossAttributableToOwnersOfParentIFRSSummaryOfBusinessResults", "ifrs"),
        ("NetIncomeLossAttributableToOwnersOfParentUSGAAPSummaryOfBusinessResults", "usgaap"),
        ("NetIncomeLossSummaryOfBusinessResults", "jgaap"),
    ),
}
_ELEMENT = {(name): (concept, basis, rank) for concept, items in CONCEPTS.items() for rank, (name, basis) in enumerate(items)}
_CTX_ID = re.compile(r"^(CurrentYear|Prior[1-4]Year)(Duration|Instant)$")  # whole-entity contexts: no dimensions
_NONFRACTION = re.compile(r"<(?:\w+:)?nonFraction\b([^>]*?)(?:/>|>(.*?)</(?:\w+:)?nonFraction>)", re.S | re.I)
_ATTR = re.compile(r'([\w:.-]+)\s*=\s*"([^"]*)"')
_CONTEXT = re.compile(r'<(?:\w+:)?context\b[^>]*\bid="([^"]+)"[^>]*>(.*?)</(?:\w+:)?context>', re.S)
_SUMMARY_MEMBER, _HEADER_MEMBER = "0101010_honbun", "0000000_header"


def sec_code_from_ticker(ticker: str | None) -> str | None:
    """`7203.T` / `285A` -> `72030` / `285A0` (EDINET security codes are the 4-character code plus a check digit 0)."""
    if not ticker:
        return None
    m = re.fullmatch(r"([0-9A-Z]{4})(?:\.T)?", ticker.strip().upper())
    return m.group(1) + "0" if m else None


def match_edinet(uni: pd.DataFrame, filings: pd.DataFrame) -> pd.DataFrame:
    """Link universe firms to EDINET: `edinet_code`, `sec_code`, ticker. Returns `firm_id, edinet_code, sec_code, match`."""
    by_edinet = filings.drop_duplicates("edinet_code").set_index("edinet_code") if len(filings) else pd.DataFrame()
    codes_for_sec: dict[str, set[str]] = {}
    for sec, ed in zip(filings.get("sec_code", []), filings.get("edinet_code", []), strict=False):
        codes_for_sec.setdefault(str(sec), set()).add(str(ed))
    rows = []
    for _, row in uni.iterrows():
        ed, sec, match = None, None, "unmatched"
        given_ed = (_text(row, "edinet_code") or "").upper()
        given_sec = _text(row, "sec_code")
        if given_sec and len(given_sec) == 4:
            given_sec += "0"
        for kind, key in (("edinet_code", given_ed), ("sec_code", given_sec), ("ticker", sec_code_from_ticker(_text(row, "ticker")))):
            if not key:
                continue
            if kind == "edinet_code":
                if key in by_edinet.index:
                    ed, match = key, kind
                    sec = str(by_edinet.loc[key, "sec_code"] or "") or None
            else:
                eds = codes_for_sec.get(key, set())
                if len(eds) == 1:
                    ed, sec, match = next(iter(eds)), key, kind
                elif len(eds) > 1:
                    match = "ambiguous"
            if match != "unmatched":
                break
        rows.append({"firm_id": str(row["firm_id"]), "edinet_code": ed, "sec_code": sec, "match": match})
    return pd.DataFrame(rows, columns=["firm_id", "edinet_code", "sec_code", "match"])


def parse_day(payload: Any) -> list[dict[str, Any]]:
    """The Yuho and amended-Yuho entries of one day's list, as compact records (those with a security code)."""
    out = []
    for r in (payload or {}).get("results") or []:
        if r.get("docTypeCode") in DOC_TYPES and r.get("secCode") and r.get("docID"):
            out.append(
                {
                    "doc_id": r["docID"],
                    "doc_type": DOC_TYPES[r["docTypeCode"]],
                    "edinet_code": r.get("edinetCode"),
                    "sec_code": str(r["secCode"]),
                    "filer_name": r.get("filerName"),
                    "period_start": r.get("periodStart"),
                    "period_end": r.get("periodEnd"),
                    "submitted": r.get("submitDateTime"),
                    "xbrl": r.get("xbrlFlag") == "1",
                }
            )
    return out


def _number(raw: str, attrs: dict[str, str]) -> float | None:
    text = re.sub(r"<[^>]+>", "", raw or "").strip()
    fmt = attrs.get("format", "").lower()
    if fmt.endswith("zerodash") or text in {"-", "－", "—", "―"}:
        val = 0.0
    else:
        text = text.replace(".", "").replace(",", ".") if "numcommadecimal" in fmt else text.replace(",", "")
        m = re.search(r"\d+(?:\.\d+)?", text.replace(" ", ""))
        if not m:
            return None
        val = float(m.group(0))
    try:
        val *= 10 ** int(attrs.get("scale") or 0)
    except ValueError:
        return None
    return -val if attrs.get("sign") == "-" else val


def parse_contexts(header: str) -> dict[str, tuple[str | None, str]]:
    """`{context id: (start or None, end/instant)}` for the whole-entity contexts of a Yuho header."""
    out: dict[str, tuple[str | None, str]] = {}
    for cid, body in _CONTEXT.findall(header):
        if not _CTX_ID.match(cid):
            continue
        start = re.search(r"<(?:\w+:)?startDate>\s*([\d-]+)\s*<", body)
        end = re.search(r"<(?:\w+:)?(?:endDate|instant)>\s*([\d-]+)\s*<", body)
        if end:
            out[cid] = (start.group(1) if start else None, end.group(1))
    return out


def parse_summary(summary_html: str, header_xml: str) -> list[dict[str, Any]]:
    """
    Yen-valued whole-entity facts for the mapped concepts, per period, from a Yuho summary section. Per
    (concept, period) the highest-priority element is used; conflicting values for the same element are dropped.
    """
    ctx = parse_contexts(header_xml)
    seen: dict[tuple[str, str, str, str], set[float]] = {}
    for attr_text, inner in _NONFRACTION.findall(summary_html):
        attrs = dict(_ATTR.findall(attr_text))
        local = attrs.get("name", "").split(":")[-1]
        cid = attrs.get("contextRef", "")
        if local not in _ELEMENT or cid not in ctx or attrs.get("unitRef") != "JPY" or "xsi:nil" in attrs:
            continue
        val = _number(inner, attrs)
        if val is None:
            continue
        concept, basis, _ = _ELEMENT[local]
        start, end = ctx[cid]
        seen.setdefault((concept, end, start or "", local), set()).add(val)
    conflicted = {(concept, end) for (concept, end, _, _), vals in seen.items() if len(vals) != 1}
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for (concept, end, start, local), vals in seen.items():
        if (concept, end) in conflicted:  # never fall back to a lower-priority element when a value is in doubt
            continue
        _, basis, rank = _ELEMENT[local]
        cur = best.get((concept, end))
        if cur is None or rank < cur["_rank"]:
            best[(concept, end)] = {"_rank": rank, "concept": concept, "period_end": end, "period_start": start or None,
                                    "value": next(iter(vals)), "source_element": local, "basis": basis}
    return sorted(({k: v for k, v in r.items() if k != "_rank"} for r in best.values()), key=lambda r: (r["concept"], r["period_end"]))


def trim_zip(full: bytes) -> tuple[bytes | None, str]:
    """Keep only the verbatim summary and header members of a Yuho ZIP. Returns `(zip bytes or None, status)`."""
    if full[:2] != b"PK":
        return None, "not_zip"
    with zipfile.ZipFile(io.BytesIO(full)) as zf:
        keep = [n for n in zf.namelist() if "PublicDoc" in n and (_SUMMARY_MEMBER in n or _HEADER_MEMBER in n) and n.lower().endswith(".htm")]
        if not any(_SUMMARY_MEMBER in n for n in keep):
            return None, "no_summary"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
            for n in keep:
                out.writestr(n, zf.read(n))
    return buf.getvalue(), "ok"


def facts_from_zip(data: bytes) -> list[dict[str, Any]]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        summ = next((n for n in names if _SUMMARY_MEMBER in n), None)
        head = next((n for n in names if _HEADER_MEMBER in n), None)
        if not summ or not head:
            return []
        return parse_summary(zf.read(summ).decode("utf-8", "replace"), zf.read(head).decode("utf-8", "replace"))


def _fiscal_year(period_end: str) -> int:
    y, m = int(period_end[:4]), int(period_end[5:7])
    return y - 1 if m <= 5 else y  # March year-ends belong to the fiscal year that started the previous April


@register_source
class JPEDINETSummary(_RateLimited):
    name = "jp_edinet_summary"
    provider = "EDINET (Financial Services Agency, Japan), via the Felo wrapper or the official API"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "EDINET terms of use (FSA Japan); redistribution terms not yet verified"
    attribution = "EDINET, Financial Services Agency of Japan"
    redistribution = "fetch_only"
    tier = "scoped"
    credentials = ()  # FELO_API_KEY or EDINET_API_KEY: resolved in `_backend`, since either one is enough
    outputs = ("jp_edinet_filings.parquet", "jp_edinet_crosswalk.parquet", "jp_edinet_facts.parquet")
    min_interval = 1.0  # unknown limits (beta wrapper; the official API publishes none): conservative
    start_date: ClassVar[str] = "2018-01-01"
    end_date: ClassVar[str | None] = None  # default: yesterday
    save_every: ClassVar[int] = 25

    def _dir(self, home: DataHome) -> Path:
        return home.raw(self.name)

    def _backend(self, home: DataHome) -> tuple[str, dict[str, str], str]:
        felo, edinet = home.credential("FELO_API_KEY"), home.credential("EDINET_API_KEY")
        if felo:
            return FELO_BASE, {"Authorization": f"Bearer {felo}"}, "felo"
        if edinet:
            return EDINET_BASE, {"Ocp-Apim-Subscription-Key": edinet}, "edinet"
        raise SourceUnavailable(f"{self.name}: set FELO_API_KEY or EDINET_API_KEY in the environment or {home.root / '.env'}")

    def _get(self, base: str, headers: dict[str, str], path: str, params: dict[str, str], saved: str) -> bytes:
        """One request, no retry: any failure stops the run (`SourceUnavailable`), and `saved` says what is kept."""
        self._throttle()
        url = f"{base}{path}?{urllib.parse.urlencode(params)}"
        try:
            return http.get_bytes(url, timeout=(120), headers={**headers, "Accept": "*/*"})
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and path.startswith("/documents/"):
                raise
            hint = {429: "rate limited", 402: "payment or quota required: check the Felo plan or credits", 401: "check the API key", 403: "check the API key"}.get(exc.code, "server error")
            raise SourceUnavailable(f"{self.name}: HTTP {exc.code} ({hint}); stopped, {saved}; re-run to resume") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}); stopped, {saved}; re-run to resume") from exc

    # ---- state ---------------------------------------------------------------------------------------------
    @staticmethod
    def _load_state(raw: Path) -> dict[str, Any]:
        p = raw / "state.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"days": {}, "filings": [], "docs": {}}

    @staticmethod
    def _save_state(raw: Path, state: dict[str, Any]) -> None:
        raw.mkdir(parents=True, exist_ok=True)
        p = raw / "state.json"
        tmp = p.with_name("state.json.part")
        tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        tmp.replace(p)

    @staticmethod
    def _atomic(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)

    def _business_days(self) -> list[str]:
        d0 = date.fromisoformat(self.start_date)
        d1 = date.fromisoformat(self.end_date) if self.end_date else date.today() - timedelta(days=1)
        return [(d0 + timedelta(n)).isoformat() for n in range((d1 - d0).days + 1) if (d0 + timedelta(n)).weekday() < 5]

    # ---- fetch ---------------------------------------------------------------------------------------------
    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        base, headers, backend = self._backend(home)
        uni = _universe_rows(self, home)
        raw = self._dir(home)
        days_dir, docs_dir = raw / "days", raw / "docs"
        state = self._load_state(raw)
        state["backend"] = backend
        written: list[Path] = []
        new_days = new_docs = 0
        try:
            # Phase 1: the day archive.
            for ds in self._business_days():
                path = days_dir / f"{ds}.json.gz"
                if path.exists() and not refresh:
                    if ds not in state["days"]:  # saved by a run that stopped before it wrote the state
                        rows = parse_day(json.loads(gzip.decompress(path.read_bytes())))
                        state["filings"] = [f for f in state["filings"] if f["day"] != ds] + [{**r, "day": ds} for r in rows]
                        state["days"][ds] = len(rows)
                    written.append(path)
                    continue
                body = self._get(base, headers, "/documents.json", {"date": ds, "type": "2"},
                                 f"{new_days} new days saved, next day {ds}")
                try:
                    payload = json.loads(body)
                    ok = isinstance(payload.get("results"), list) and str((payload.get("metadata") or {}).get("status")) == "200"
                except (ValueError, AttributeError):
                    ok = False
                if not ok:
                    raise SourceUnavailable(f"{self.name}: unexpected response for {ds}; stopped, {new_days} new days saved; re-run to resume")
                self._atomic(path, gzip.compress(body, mtime=0))
                rows = parse_day(payload)
                state["filings"] = [f for f in state["filings"] if f["day"] != ds] + [{**r, "day": ds} for r in rows]
                state["days"][ds] = len(rows)
                written.append(path)
                new_days += 1
                if new_days % self.save_every == 0:
                    self._save_state(raw, state)

            # Phase 2: the documents of the universe's firms.
            filings = pd.DataFrame(state["filings"])
            cw = match_edinet(uni, filings) if len(filings) else match_edinet(uni, pd.DataFrame(columns=["edinet_code", "sec_code"]))
            (raw / "crosswalk.json").write_text(cw.to_json(orient="records", force_ascii=False), encoding="utf-8")
            written.append(raw / "crosswalk.json")
            wanted = set(cw["edinet_code"].dropna())
            todo = [f for f in state["filings"] if f["edinet_code"] in wanted and f["xbrl"]]
            for f in sorted(todo, key=lambda f: f["doc_id"]):
                doc, path = f["doc_id"], docs_dir / f"{f['doc_id']}.zip"
                if path.exists() and not refresh:
                    written.append(path)
                    continue
                if state["docs"].get(doc, {}).get("status") in {"missing", "not_zip", "no_summary"} and not refresh:
                    continue
                try:
                    full = self._get(base, headers, f"/documents/{doc}", {"type": "1"},
                                     f"{new_days} new days and {new_docs} new documents saved")
                except urllib.error.HTTPError:  # 404: the provider does not have it; remember, do not ask again
                    state["docs"][doc] = {"status": "missing"}
                    continue
                trimmed, status = trim_zip(full)
                state["docs"][doc] = {"status": status, "sha256_full": hashlib.sha256(full).hexdigest(), "bytes_full": len(full)}
                if trimmed is not None:
                    self._atomic(path, trimmed)
                    written.append(path)
                    new_docs += 1
                if new_docs % self.save_every == 0:
                    self._save_state(raw, state)
        finally:
            self._save_state(raw, state)  # whatever happened above, what was fetched is recorded
        written.append(raw / "state.json")
        return written

    # ---- build ---------------------------------------------------------------------------------------------
    def build(self, home: DataHome) -> list[Path]:
        raw = self._dir(home)
        if not (raw / "state.json").exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); run with a universe first")
        state = self._load_state(raw)
        filings = pd.DataFrame(state["filings"], columns=["doc_id", "doc_type", "edinet_code", "sec_code", "filer_name",
                                                           "period_start", "period_end", "submitted", "xbrl", "day"])
        cw_path = raw / "crosswalk.json"
        cw = pd.read_json(cw_path, orient="records", dtype=str) if cw_path.exists() else pd.DataFrame(columns=["firm_id", "edinet_code", "sec_code", "match"])
        firm_of = dict(zip(cw["edinet_code"], cw["firm_id"], strict=False)) if len(cw) else {}
        have = {p.stem for p in (raw / "docs").glob("*.zip")} if (raw / "docs").exists() else set()
        filings["has_summary"] = filings["doc_id"].isin(have)
        counts = filings[filings["has_summary"]].groupby("edinet_code").size()
        cw["filings_with_summary"] = cw["edinet_code"].map(counts).fillna(0).astype(int)

        obs: list[dict[str, Any]] = []
        for f in filings[filings["has_summary"]].itertuples():
            data = (raw / "docs" / f"{f.doc_id}.zip").read_bytes()
            for r in facts_from_zip(data):
                obs.append({"edinet_code": f.edinet_code, "sec_code": f.sec_code, "doc_id": f.doc_id,
                            "filed": (f.submitted or "")[:10], **r})
        cols = ["firm_id", "edinet_code", "sec_code", "concept", "period_end", "fiscal_year", "currency", "basis",
                "value_first", "filed_first", "doc_first", "value_latest", "filed_latest", "doc_latest", "n_values", "n_filings"]
        if obs:
            df = pd.DataFrame(obs).sort_values(["edinet_code", "concept", "period_end", "filed", "doc_id"])
            rows = []
            for (ed, concept, end), g in df.groupby(["edinet_code", "concept", "period_end"], sort=True):
                first, last = g.iloc[0], g.iloc[-1]
                rows.append({"firm_id": firm_of.get(ed), "edinet_code": ed, "sec_code": first["sec_code"], "concept": concept,
                             "period_end": end, "fiscal_year": _fiscal_year(end), "currency": "JPY", "basis": last["basis"],
                             "value_first": first["value"], "filed_first": first["filed"], "doc_first": first["doc_id"],
                             "value_latest": last["value"], "filed_latest": last["filed"], "doc_latest": last["doc_id"],
                             "n_values": int(g["value"].nunique()), "n_filings": int(g["doc_id"].nunique())})
            facts = pd.DataFrame(rows, columns=cols)
        else:
            facts = pd.DataFrame(columns=cols)
        return [
            write_table_file(filings.drop(columns=["day"]), home.processed / self.outputs[0]),
            write_table_file(cw, home.processed / self.outputs[1]),
            write_table_file(facts, home.processed / self.outputs[2]),
        ]


__all__ = ["CONCEPTS", "JPEDINETSummary", "facts_from_zip", "match_edinet", "parse_day", "parse_summary", "trim_zip"]
