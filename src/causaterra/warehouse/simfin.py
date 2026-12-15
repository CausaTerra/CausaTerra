"""
causaterra.warehouse.simfin
`simfin_statements` (`tier="scoped"`, `redistribution="fetch_only"`): annual income-statement, balance-sheet and
cash-flow items from the SimFin v3 API, for firms in the target universe.

SimFin is a commercial data provider whose terms restrict redistribution, so this source is `fetch_only`: its
tables stay out of public deposits, and, unlike the open sources, it never writes identifiers into the shared
firm spine (`entities/firms.parquet`), so nothing derived from SimFin leaks into open data.

Needs `SIMFIN_API_KEY` (environment or `<home>/.env`). The key is only ever sent as a request header; it is
never written to the catalog, the cache or an error message.

Firms are linked by the universe's `simfin_id`, else by exact ISIN, else by exact ticker (no exchange-suffix
stripping, because `BP` and `BP.L` are different listings). A ticker or ISIN shared by several SimFin entries is
reported `ambiguous`, never guessed.

SimFin returns each statement row's own `Publish Date` and `Restated` flag; both are kept. Values are the
provider's, in the statement currency, with the provider's own signs (e.g. R&D and capex are negative).
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
from datetime import date
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import (
    _RateLimited,
    _read_cache,
    _text,
    _universe_rows,
    _write_cache,
)

SIMFIN_API = "https://backend.simfin.com/api/v3"

# concept -> (statement, candidate SimFin columns). The first column holding a value in the row is used.
CONCEPTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "total_assets": ("BS", ("Total Assets",)),
    "short_term_debt": ("BS", ("Short Term Debt",)),
    "long_term_debt": ("BS", ("Long Term Debt",)),
    "total_revenue": ("PL", ("Revenue", "Sales & Services Revenue")),
    "net_income": ("PL", ("Net Income", "Net Income (Common)")),
    "rnd_expense": ("PL", ("Research & Development",)),
    "capex": ("CF", ("Change in Fixed Assets & Intangibles", "Acquisition of Fixed Assets & Intangibles")),
}


def match_simfin(uni: pd.DataFrame, companies: list[dict[str, Any]]) -> pd.DataFrame:
    """
    Link universe firms to SimFin ids: `simfin_id`, exact ISIN, exact ticker. Returns
    `firm_id, simfin_id, match, simfin_name, simfin_ticker` (`simfin_id` NA when unmatched).
    """

    def index(field: str) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for c in companies:
            v = str(c.get(field) or "").strip().upper()
            if v and c.get("id") is not None:
                out.setdefault(v, []).append(c)
        return out

    by_id = {int(c["id"]): c for c in companies if c.get("id") is not None}
    by_isin, by_ticker = index("isin"), index("ticker")

    rows = []
    for _, row in uni.iterrows():
        sid, match, rec = None, "unmatched", None
        given = _text(row, "simfin_id")
        isin, ticker = (_text(row, "isin") or "").upper(), (_text(row, "ticker") or "").upper()
        if given and given.isdigit():
            sid, match, rec = int(given), "simfin_id", by_id.get(int(given))
        else:
            for kind, key, table in (("isin", isin, by_isin), ("ticker", ticker, by_ticker)):
                hits = table.get(key, []) if key else []
                if len({int(h["id"]) for h in hits}) == 1:
                    rec = hits[0]
                    sid, match = int(rec["id"]), kind
                    break
                if len(hits) > 1:
                    match = "ambiguous"
                    break
        rows.append(
            {
                "firm_id": str(row["firm_id"]),
                "simfin_id": sid,
                "match": match,
                "simfin_name": (rec or {}).get("name"),
                "simfin_ticker": (rec or {}).get("ticker"),
            }
        )
    out = pd.DataFrame(rows)
    out["simfin_id"] = out["simfin_id"].astype("Int64")
    return out


def extract_statement_facts(payload: Any) -> list[dict[str, Any]]:
    """
    Annual facts from a `companies/statements/compact` payload. Rows flagged TTM are skipped. For each
    concept the first candidate column that holds a value is used. Returns one record per
    (concept, report date) with currency, publish date, restated flag and the provider's source URL.
    """
    out: list[dict[str, Any]] = []
    for comp in payload if isinstance(payload, list) else []:
        currency = comp.get("currency")
        for st in comp.get("statements") or []:
            stype, cols = st.get("statement"), st.get("columns") or []
            pos = {c: i for i, c in enumerate(cols)}
            for concept, (want, candidates) in CONCEPTS.items():
                if want != stype:
                    continue
                for row in st.get("data") or []:
                    if "TTM" in pos and row[pos["TTM"]]:
                        continue
                    val, col = next(
                        ((row[pos[c]], c) for c in candidates if c in pos and row[pos[c]] is not None), (None, None)
                    )
                    end = row[pos["Report Date"]] if "Report Date" in pos else None
                    if val is None or not end:
                        continue
                    fy = row[pos["Fiscal Year"]] if "Fiscal Year" in pos else None
                    out.append(
                        {
                            "concept": concept,
                            "period_end": end,
                            "year": int(fy) if fy else int(end[:4]),
                            "currency": currency,
                            "value": float(val),
                            "source_column": col,
                            "statement": stype,
                            "publish_date": row[pos["Publish Date"]] if "Publish Date" in pos else None,
                            "restated": bool(row[pos["Restated"]]) if "Restated" in pos else None,
                            "source_url": row[pos["Source"]] if "Source" in pos else None,
                        }
                    )
    return sorted(out, key=lambda r: (r["concept"], r["period_end"]))


@register_source
class SimFinStatements(_RateLimited):
    name = "simfin_statements"
    provider = "SimFin v3 API, backend.simfin.com (commercial provider; terms restrict redistribution)"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "SimFin terms of use"
    attribution = "SimFin"
    redistribution = "fetch_only"
    tier = "scoped"
    credentials = ("SIMFIN_API_KEY",)
    outputs = ("simfin_crosswalk.parquet", "simfin_facts.parquet")
    min_interval = 0.55  # the pacing SP10 ran at without being refused; official limits are not published
    max_retries: ClassVar[int] = 3  # on HTTP 429: wait Retry-After, or 3 s x attempt, capped
    retry_cap: ClassVar[float] = 60.0
    start: ClassVar[str] = "2009-01-01"

    def _dir(self, home: DataHome) -> Path:
        return home.raw(self.name)

    def _get(self, path: str, key: str, params: dict[str, str] | None = None) -> bytes:
        url = f"{SIMFIN_API}/{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
        headers = {"Authorization": f"api-key {key}", "Accept": "application/json"}
        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                return http.get_bytes(url, timeout=60, headers=headers)
            except urllib.error.HTTPError as exc:
                if exc.code != 429 or attempt == self.max_retries:
                    raise
                try:
                    wait = float((exc.headers or {}).get("Retry-After", 3 * (attempt + 1)))
                except (TypeError, ValueError):
                    wait = 3.0 * (attempt + 1)
                if wait > self.retry_cap:
                    raise
                time.sleep(max(wait, 0.0))
        raise AssertionError("unreachable")

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        key = self.require(home)["SIMFIN_API_KEY"]
        uni = _universe_rows(self, home)
        raw = self._dir(home)
        index_path = raw / "index.json"
        index: dict[str, str] = {} if refresh else _read_cache(index_path)
        written = [index_path]
        try:
            list_path = raw / "companies_list.json"
            if refresh or not list_path.exists():
                list_path.write_bytes(self._get("companies/list", key))
            written.append(list_path)
            cw = match_simfin(uni, json.loads(list_path.read_text(encoding="utf-8")))
            cw_path = raw / "crosswalk.json"  # the matches this run made, so `build` needs no universe
            cw_path.write_text(cw.to_json(orient="records", force_ascii=False), encoding="utf-8")
            written.append(cw_path)
            end = date.today().isoformat()
            for sid in sorted({int(i) for i in cw["simfin_id"].dropna()}):
                path = raw / f"statements_{sid}.json"
                if path.exists() and not refresh:
                    written.append(path)
                    continue
                if index.get(str(sid)) == "no_statements":  # remembered 404: do not spend another call
                    continue
                try:
                    body = self._get(
                        "companies/statements/compact",
                        key,
                        {"id": str(sid), "statements": "PL,BS,CF", "period": "fy", "start": self.start, "end": end},
                    )
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:
                        index[str(sid)] = "no_statements"
                        _write_cache(index_path, index)
                        continue
                    raise
                path.write_bytes(body)
                index[str(sid)] = "ok"
                written.append(path)
                _write_cache(index_path, index)
        except urllib.error.HTTPError as exc:
            _write_cache(index_path, index)
            hint = {401: " (check SIMFIN_API_KEY)", 403: " (check SIMFIN_API_KEY and plan)", 429: " (rate limited)"}.get(exc.code, "")
            raise SourceUnavailable(f"{self.name}: SimFin HTTP {exc.code}{hint}; re-run to resume") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            _write_cache(index_path, index)
            raise SourceUnavailable(f"{self.name}: SimFin request failed ({exc}); re-run to resume") from exc
        _write_cache(index_path, index)
        return written

    def build(self, home: DataHome) -> list[Path]:
        raw = self._dir(home)
        if not (raw / "crosswalk.json").exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); run with a universe first")
        cw = pd.read_json(raw / "crosswalk.json", orient="records", dtype={"firm_id": str, "simfin_id": "Int64"})
        cw["firm_id"] = cw["firm_id"].astype(str)
        rows: list[dict[str, Any]] = []
        for fid, sid in zip(cw["firm_id"], cw["simfin_id"], strict=True):
            path = raw / f"statements_{int(sid)}.json" if pd.notna(sid) else None
            if path is None or not path.exists():
                continue
            for rec in extract_statement_facts(json.loads(path.read_text(encoding="utf-8"))):
                rows.append({"firm_id": fid, "simfin_id": int(sid), **rec})
        cw["facts_status"] = [
            "unmatched" if pd.isna(s) else ("ok" if (raw / f"statements_{int(s)}.json").exists() else "not_fetched")
            for s in cw["simfin_id"]
        ]
        facts = pd.DataFrame(rows)
        if facts.empty:
            facts = pd.DataFrame(columns=["firm_id", "simfin_id", "concept", "period_end", "year", "currency", "value"])
        return [
            write_table_file(cw, home.processed / self.outputs[0]),
            write_table_file(facts, home.processed / self.outputs[1]),
        ]


__all__ = ["CONCEPTS", "SimFinStatements", "extract_statement_facts", "match_simfin"]
