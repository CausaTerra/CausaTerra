"""
causaterra.warehouse.wikidata
`wikidata_financials` (`tier="scoped"`, CC0): dated total assets, total revenue and net income
that Wikidata editors have recorded for a firm, found through the firm's LEI (P1278) or ISIN
(P946) and read from the public SPARQL endpoint.

This is a gap-filler, not a financial database: coverage is patchy and the figures are
crowd-sourced. The source therefore keeps the *unit* of every value (Wikidata quantities carry
a currency; the legacy SP10 script dropped it) and never guesses between conflicting values.
When a firm-year-metric has more than one distinct value in one currency, `value` is left
blank and `n_values` says how many were found.

Reads the universe passed to `ingest(..., universe=...)` or the firm spine (`firm_id`, plus
`lei` and/or `isin`). Answers are cached under `raw/wikidata_financials/`, so a failed or
rate-limited run resumes and `build` is offline.
"""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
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
    clean_lei,
)

SPARQL_URL = "https://query.wikidata.org/sparql"
ID_PROPERTIES: dict[str, str] = {"lei": "P1278", "isin": "P946"}
METRICS: dict[str, str] = {"P2403": "total_assets", "P2139": "total_revenue", "P2295": "net_income"}
_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
_QID_RE = re.compile(r"Q\d+$")


def clean_isin(value: object) -> str | None:
    if value is None or pd.isna(value):
        return None
    isin = str(value).strip().upper()
    return isin if _ISIN_RE.match(isin) else None


def build_query(id_property: str, metric_property: str, ids: list[str], year_min: int, year_max: int) -> str:
    """SPARQL for one batch of identifiers; ids must already be validated (letters and digits only)."""
    if not all(re.fullmatch(r"[A-Z0-9]+", i) for i in ids):
        raise ValueError("identifiers must be alphanumeric before they go into a query")
    values = " ".join(f'"{i}"' for i in ids)
    m = metric_property
    return f"""
SELECT ?id ?year ?val ?unit ?cur WHERE {{
  VALUES ?id {{ {values} }}
  ?item wdt:{id_property} ?id .
  ?item p:{m} ?st .
  ?st psv:{m} ?v ; pq:P585 ?date .
  ?v wikibase:quantityAmount ?val ; wikibase:quantityUnit ?unit .
  OPTIONAL {{ ?unit wdt:P498 ?cur }}
  BIND(YEAR(?date) AS ?year)
  FILTER(?year >= {int(year_min)} && ?year <= {int(year_max)})
}}"""


def parse_bindings(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Rows `{id, year, value, unit_qid, currency}` from a SPARQL JSON result; malformed rows are skipped."""
    out: list[dict[str, Any]] = []
    for b in (payload.get("results") or {}).get("bindings", []):
        try:
            unit = b["unit"]["value"].rsplit("/", 1)[-1]
            out.append(
                {
                    "id": b["id"]["value"],
                    "year": int(b["year"]["value"]),
                    "value": float(b["val"]["value"]),
                    "unit_qid": unit if _QID_RE.match(unit) else None,
                    "currency": (b.get("cur") or {}).get("value"),
                }
            )
        except (KeyError, ValueError, TypeError):
            continue
    return out


@register_source
class WikidataFinancials(_RateLimited):
    name = "wikidata_financials"
    provider = "Wikidata SPARQL query service, query.wikidata.org (CC0 1.0; crowd-sourced, patchy coverage)"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "CC0-1.0"
    attribution = "Wikidata contributors"
    redistribution = "open"
    tier = "scoped"
    outputs = ("wikidata_financials.parquet",)
    min_interval = 0.5
    batch_size: ClassVar[int] = 40
    year_min: ClassVar[int] = 2010
    year_max: ClassVar[int] = 2025
    max_retries: ClassVar[int] = 4  # on HTTP 429/503/504, waiting `Retry-After` (capped) each time
    retry_cap: ClassVar[float] = 60.0

    def _get(self, url: str, headers: dict[str, str]) -> dict[str, Any]:
        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                return http.get_json(url, timeout=60, headers=headers)
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 503, 504) or attempt == self.max_retries:
                    raise
                try:
                    wait = float((exc.headers or {}).get("Retry-After", 5 * (attempt + 1)))
                except (TypeError, ValueError):
                    wait = 5.0 * (attempt + 1)
                if wait > self.retry_cap:  # a long penalty: hammering it only extends the block
                    raise
                time.sleep(max(wait, 0.0))
        raise AssertionError("unreachable")

    def _cache_path(self, home: DataHome) -> Path:
        return home.raw(self.name) / "bindings.json"

    def _id_maps(self, uni: pd.DataFrame) -> dict[str, dict[str, str]]:
        maps: dict[str, dict[str, str]] = {"lei": {}, "isin": {}}
        for _, row in uni.iterrows():
            fid = str(row["firm_id"])
            lei, isin = clean_lei(_text(row, "lei")), clean_isin(_text(row, "isin"))
            if lei:
                maps["lei"].setdefault(lei, fid)
            if isin:
                maps["isin"].setdefault(isin, fid)
        return maps

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        uni = _universe_rows(self, home)
        maps = self._id_maps(uni)
        if not (maps["lei"] or maps["isin"]):
            raise SourceUnavailable(f"{self.name}: the universe has no valid lei or isin column to search by")
        path = self._cache_path(home)
        cache: dict[str, Any] = {} if refresh else _read_cache(path)
        cache.setdefault("rows", [])
        cache.setdefault("queried", {})  # "<id_type>|<metric>" -> ids already asked about
        cache.setdefault("id_map", {})  # "<id_type>|<id>" -> firm_id
        cache["year_range"] = [self.year_min, self.year_max]
        headers = {"Accept": "application/sparql-results+json"}
        try:
            for id_type, prop in ID_PROPERTIES.items():
                for ident, fid in maps[id_type].items():
                    cache["id_map"][f"{id_type}|{ident}"] = fid
                for metric in METRICS:
                    done = set(cache["queried"].get(f"{id_type}|{metric}", []))
                    todo = [i for i in maps[id_type] if i not in done]
                    for start in range(0, len(todo), self.batch_size):
                        batch = todo[start : start + self.batch_size]
                        q = build_query(prop, metric, batch, self.year_min, self.year_max)
                        payload = self._get(f"{SPARQL_URL}?format=json&query={urllib.parse.quote(q)}", headers)
                        for r in parse_bindings(payload):
                            cache["rows"].append({**r, "id_type": id_type, "metric": METRICS[metric]})
                        cache["queried"].setdefault(f"{id_type}|{metric}", []).extend(batch)
                        _write_cache(path, cache)
        except urllib.error.HTTPError as exc:
            _write_cache(path, cache)
            after = (exc.headers or {}).get("Retry-After")
            wait = f"; the server asks for {after}s before retrying" if after else ""
            raise SourceUnavailable(
                f"{self.name}: Wikidata HTTP {exc.code} (rate limit or timeout){wait}; re-run to resume from {path}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            _write_cache(path, cache)
            raise SourceUnavailable(f"{self.name}: Wikidata request failed ({exc}); re-run to resume") from exc
        _write_cache(path, cache)
        return [path]

    def build(self, home: DataHome) -> list[Path]:
        path = self._cache_path(home)
        if not path.exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({path}); run with a universe first")
        cache = _read_cache(path)
        cols = ["firm_id", "year", "metric", "value", "currency", "unit_qid", "n_values", "id_types"]
        df = pd.DataFrame(cache.get("rows", []))
        if df.empty:
            return [write_table_file(pd.DataFrame(columns=cols), home.processed / self.outputs[0])]
        id_map = cache.get("id_map", {})
        df["firm_id"] = [id_map.get(f"{t}|{i}") for t, i in zip(df["id_type"], df["id"], strict=True)]
        df = df.dropna(subset=["firm_id"])
        key = ["firm_id", "metric", "year", "unit_qid", "currency"]
        for c in ("unit_qid", "currency"):
            df[c] = df[c].astype(object).where(df[c].notna(), "")  # keep NaN-keyed rows in groupby
        id_types = df.groupby(key)["id_type"].agg(lambda s: ",".join(sorted(set(s)))).rename("id_types")
        uniq = df.drop_duplicates([*key, "value"])  # the same fact reached by LEI and by ISIN counts once
        g = uniq.groupby(key)["value"]
        out = pd.concat([g.nunique().rename("n_values"), g.first().rename("value"), id_types], axis=1).reset_index()
        out.loc[out["n_values"] > 1, "value"] = np.nan  # conflicting values: never pick one silently
        for c in ("unit_qid", "currency"):
            out[c] = out[c].replace("", pd.NA)
        out = out.sort_values(["firm_id", "metric", "year", "currency"]).reset_index(drop=True)
        return [write_table_file(out[cols], home.processed / self.outputs[0])]


__all__ = ["WikidataFinancials", "build_query", "clean_isin", "parse_bindings"]
