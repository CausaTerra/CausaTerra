"""
causaterra.warehouse.spine
Field-agnostic entity-spine sources that resolve a study universe onto open identifiers
and write the Parquet spine (`entities/firms.parquet`, `entities/entity_links.parquet`):

- `gleif_lei` (`tier="scoped"`, CC0): LEI, registry id and direct/ultimate parent links from
  the GLEIF API. A firm is matched by its LEI when the universe has one, otherwise by an
  *exact* normalised legal-name match within its country. Fuzzy hits are never accepted.
- `openfigi` (`tier="scoped"`): FIGI / composite FIGI from ISIN, or ticker + exchange code.

Both read the target universe passed to `ingest(..., universe=...)` (or the existing firm
spine) and cache every API answer under `raw/<source>/`, so `build` is offline and a
rate-limited or interrupted fetch resumes where it stopped.

Universe columns used (all optional except an id): `firm_id` (or `ticker`), `lei`, `name`
(or `company_hint`), `country_iso2`, `isin`, `ticker`, `exch_code`.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source

GLEIF_API = "https://api.gleif.org/api/v1"
OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"

_LEI_RE = re.compile(r"^[A-Z0-9]{18}[0-9]{2}$")
_LEGAL_FORMS = frozenset(
    {
        "plc", "ltd", "limited", "inc", "incorporated", "corp", "corporation", "co", "company",
        "sa", "ag", "nv", "se", "spa", "oyj", "ab", "asa", "as", "kk", "llc", "lp", "bv", "gmbh",
        "sarl", "srl", "pte", "bhd", "tbk", "pcl", "the",
    }
)  # fmt: skip


# --------------------------------------------------------------------------- pure helpers
def normalize_name(name: object) -> str:
    """Lower-case ASCII name without punctuation or trailing legal-form words (`Inc.`, `plc`, ...)."""
    if name is None or (isinstance(name, float) and np.isnan(name)) or pd.isna(name):
        return ""
    text = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", " ", text.lower().replace(".", "").replace("&", " and "))
    tokens = text.split()
    while tokens and tokens[-1] in _LEGAL_FORMS:
        tokens.pop()
    while tokens and tokens[0] == "the":
        tokens.pop(0)
    return " ".join(tokens)


def clean_lei(value: object) -> str | None:
    if value is None or pd.isna(value):
        return None
    lei = str(value).strip().upper()
    return lei if _LEI_RE.match(lei) else None


def parse_gleif_record(rec: dict[str, Any] | None) -> dict[str, Any] | None:
    """Flatten one GLEIF `lei-records` item to the fields the spine keeps."""
    if not rec:
        return None
    attrs = rec.get("attributes") or {}
    ent = attrs.get("entity") or {}
    return {
        "lei": rec.get("id") or attrs.get("lei"),
        "legal_name": (ent.get("legalName") or {}).get("name"),
        "country_iso2": (ent.get("legalAddress") or {}).get("country"),
        "registry_authority_id": (ent.get("registeredAt") or {}).get("id"),
        "registry_entity_id": ent.get("registeredAs"),
        "entity_status": ent.get("status"),
        "registration_status": (attrs.get("registration") or {}).get("status"),
    }


def pick_exact_name_match(name: str, hits: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    """
    Choose the GLEIF search hit whose normalised legal name equals `name`.
    Returns `(record, status)` with status `name_exact`, `ambiguous` or `no_match`.
    """
    target = normalize_name(name)
    if not target:
        return None, "no_match"
    exact = [h for h in (parse_gleif_record(x) for x in hits) if h and normalize_name(h["legal_name"]) == target]
    active = [h for h in exact if (h.get("entity_status") or "ACTIVE") == "ACTIVE"]
    pool = active or exact
    leis = {h["lei"] for h in pool}
    if len(leis) == 1:
        return pool[0], "name_exact"
    return None, "ambiguous" if leis else "no_match"


def pick_figi(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer the primary-listing common equity entry among OpenFIGI candidates."""
    if not items:
        return None

    def rank(it: dict[str, Any]) -> tuple[int, int]:
        common = (it.get("securityType2") or "").lower() == "common stock"
        equity = (it.get("marketSector") or "").lower() == "equity"
        return (0 if (common and equity) else 1, 0 if it.get("exchCode") else 1)

    return sorted(items, key=rank)[0]


def _universe_rows(src: Source, home: DataHome) -> pd.DataFrame:
    uni = src.target_universe(home)
    if uni is None or uni.empty:
        raise SourceUnavailable(f"{src.name}: pass --universe <file> or build entities/firms first")
    df = uni.copy()
    if "firm_id" not in df.columns:
        if "ticker" not in df.columns:
            raise SourceUnavailable(f"{src.name}: the universe needs a firm_id (or ticker) column")
        df["firm_id"] = df["ticker"]
    if "name" not in df.columns and "company_hint" in df.columns:
        df["name"] = df["company_hint"]
    df["firm_id"] = df["firm_id"].astype("string")
    return df.drop_duplicates("firm_id").reset_index(drop=True)


def _text(row: pd.Series, col: str) -> str | None:
    if col not in row.index or pd.isna(row[col]):
        return None
    value = str(row[col]).strip()
    return value or None


def _read_cache(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write_cache(path: Path, cache: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(cache, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def upsert_firms(home: DataHome, new: pd.DataFrame) -> Path:
    """Add rows for unseen `firm_id`s and fill blank identifier cells; never overwrite a value already there."""
    new = new.copy()
    new["firm_id"] = new["firm_id"].astype("string")
    try:
        old = home.read_entity("firms")
    except FileNotFoundError:
        return home.write_entity("firms", new)
    old["firm_id"] = old["firm_id"].astype("string")
    merged = old.set_index("firm_id").combine_first(new.set_index("firm_id")).reset_index()
    return home.write_entity("firms", merged)


def upsert_links(home: DataHome, new: pd.DataFrame, *, link_sources: tuple[str, ...]) -> Path:
    """Replace this source's earlier links for the same children, keep every other source's."""
    try:
        old = home.read_entity("entity_links")
    except FileNotFoundError:
        return home.write_entity("entity_links", new)
    drop = old["link_source"].isin(link_sources) & old["child_id"].isin(new["child_id"])
    return home.write_entity("entity_links", pd.concat([old[~drop], new], ignore_index=True))


class _RateLimited(Source):
    """Mixin-style base: a minimum gap between API calls."""

    min_interval: ClassVar[float] = 0.0
    _last_call: float = 0.0

    def _throttle(self, gap: float | None = None) -> None:
        wait = (self.min_interval if gap is None else gap) - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()


# --------------------------------------------------------------------------- GLEIF
@register_source
class GLEIFLEI(_RateLimited):
    name = "gleif_lei"
    provider = "GLEIF Global LEI Index, api.gleif.org (CC0 1.0)"
    pillar = ("general",)
    unit_key = "firm"
    frequency = "static"
    licence = "CC0-1.0"
    attribution = "Global Legal Entity Identifier Foundation (GLEIF)"
    redistribution = "open"
    tier = "scoped"
    outputs = ("gleif_lei.parquet",)
    min_interval = 1.1  # GLEIF allows 60 requests/minute

    def _cache_path(self, home: DataHome) -> Path:
        return home.raw(self.name) / "lookups.json"

    def _get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any] | None:
        """GET a GLEIF endpoint; `None` on 404 (e.g. no parent reported)."""
        url = f"{GLEIF_API}/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        self._throttle()
        try:
            return http.get_json(url, timeout=30)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def _resolve(self, row: pd.Series) -> dict[str, Any]:
        lei = clean_lei(_text(row, "lei"))
        name, country = _text(row, "name"), _text(row, "country_iso2")
        entry: dict[str, Any] = {"input_lei": lei, "input_name": name, "input_country_iso2": country}
        record: dict[str, Any] | None = None
        if lei:
            payload = self._get(f"lei-records/{lei}")
            record = parse_gleif_record((payload or {}).get("data"))
            entry["match"] = "lei" if record else "no_match"
        elif name:
            params = {"filter[entity.legalName]": name, "page[size]": "10"}
            if country:
                params["filter[entity.legalAddress.country]"] = country.upper()
            payload = self._get("lei-records", params)
            record, entry["match"] = pick_exact_name_match(name, (payload or {}).get("data") or [])
        else:
            entry["match"] = "no_input"
        entry["record"] = record
        for kind in ("direct-parent", "ultimate-parent"):
            parent = None
            if record:
                payload = self._get(f"lei-records/{record['lei']}/{kind}")
                parent = parse_gleif_record((payload or {}).get("data"))
            entry[kind.replace("-", "_")] = parent
        return entry

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        uni = _universe_rows(self, home)
        path = self._cache_path(home)
        cache = {} if refresh else _read_cache(path)
        try:
            for i, row in uni.iterrows():
                fid = str(row["firm_id"])
                if fid in cache:
                    continue
                cache[fid] = self._resolve(row)
                if (i + 1) % 25 == 0:
                    _write_cache(path, cache)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            _write_cache(path, cache)
            raise SourceUnavailable(f"{self.name}: GLEIF request failed ({exc}); re-run to resume from {path}") from exc
        _write_cache(path, cache)
        return [path]

    def build(self, home: DataHome) -> list[Path]:
        path = self._cache_path(home)
        if not path.exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({path}); run with a universe first")
        cache = _read_cache(path)
        rows, links = [], []
        for fid, e in sorted(cache.items()):
            rec = e.get("record") or {}
            d, u = e.get("direct_parent") or {}, e.get("ultimate_parent") or {}
            rows.append(
                {
                    "firm_id": fid,
                    "lei": rec.get("lei"),
                    "legal_name": rec.get("legal_name"),
                    "country_iso2": rec.get("country_iso2"),
                    "registry_authority_id": rec.get("registry_authority_id"),
                    "registry_entity_id": rec.get("registry_entity_id"),
                    "entity_status": rec.get("entity_status"),
                    "registration_status": rec.get("registration_status"),
                    "match": e.get("match"),
                    "direct_parent_lei": d.get("lei"),
                    "direct_parent_name": d.get("legal_name"),
                    "ultimate_parent_lei": u.get("lei"),
                    "ultimate_parent_name": u.get("legal_name"),
                }
            )
            for kind, parent in (("direct", d), ("ultimate", u)):
                if parent.get("lei"):
                    links.append(
                        {
                            "child_type": "firm",
                            "child_id": fid,
                            "parent_type": "legal_entity",
                            "parent_id": parent["lei"],
                            "valid_from": np.nan,
                            "valid_to": np.nan,
                            "ownership_weight": np.nan,
                            "link_source": f"gleif_{kind}_parent",
                            "as_of_fallback": True,  # GLEIF gives today's tree, not its history
                        }
                    )
        table = pd.DataFrame(rows)
        out = write_table_file(table, home.processed / self.outputs[0])
        written = [out]
        matched = table[table["lei"].notna()][["firm_id", "lei", "country_iso2"]]
        if not matched.empty:
            written.append(upsert_firms(home, matched))
        if links:
            written.append(
                upsert_links(home, pd.DataFrame(links), link_sources=("gleif_direct_parent", "gleif_ultimate_parent"))
            )
        return written


# --------------------------------------------------------------------------- OpenFIGI
@register_source
class OpenFIGI(_RateLimited):
    name = "openfigi"
    provider = "OpenFIGI API, Object Management Group / Bloomberg (free; key optional, see OPENFIGI_API_KEY)"
    pillar = ("general",)
    unit_key = "firm"
    frequency = "static"
    licence = "OpenFIGI terms of use"
    attribution = "OpenFIGI (Object Management Group)"
    redistribution = "fetch_only"  # conservative until the terms are verified for redistribution
    tier = "scoped"
    outputs = ("openfigi.parquet",)
    anon_interval: ClassVar[float] = 2.6  # 25 requests/min without a key
    keyed_interval: ClassVar[float] = 0.3

    def _cache_path(self, home: DataHome) -> Path:
        return home.raw(self.name) / "mappings.json"

    @staticmethod
    def make_job(row: pd.Series) -> dict[str, str] | None:
        isin, ticker, exch = _text(row, "isin"), _text(row, "ticker"), _text(row, "exch_code")
        if isin:
            return {"idType": "ID_ISIN", "idValue": isin.upper()}
        if ticker and exch:
            return {"idType": "TICKER", "idValue": ticker, "exchCode": exch}
        return None

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        uni = _universe_rows(self, home)
        path = self._cache_path(home)
        cache = {} if refresh else _read_cache(path)
        key = home.credential("OPENFIGI_API_KEY")
        headers = {"X-OPENFIGI-APIKEY": key} if key else {}
        batch, gap = (100, self.keyed_interval) if key else (10, self.anon_interval)
        todo: list[tuple[str, dict[str, str]]] = []
        for _, row in uni.iterrows():
            fid = str(row["firm_id"])
            job = self.make_job(row)
            if fid in cache:
                continue
            if job is None:
                cache[fid] = {"job": None, "result": None, "n_candidates": 0, "status": "no_input"}
            else:
                todo.append((fid, job))
        try:
            for start in range(0, len(todo), batch):
                chunk = todo[start : start + batch]
                self._throttle(gap)
                answers = http.post_json(OPENFIGI_URL, [j for _, j in chunk], headers=headers)
                if not isinstance(answers, list) or len(answers) != len(chunk):
                    raise SourceUnavailable(f"{self.name}: unexpected OpenFIGI response shape")
                for (fid, job), ans in zip(chunk, answers, strict=True):
                    items = (ans or {}).get("data") or []
                    best = pick_figi(items)
                    cache[fid] = {
                        "job": job,
                        "result": best,
                        "n_candidates": len(items),
                        "status": "matched" if best else "no_match",
                    }
                _write_cache(path, cache)
        except urllib.error.HTTPError as exc:
            _write_cache(path, cache)
            hint = " (rate limited; set OPENFIGI_API_KEY or wait)" if exc.code == 429 else ""
            raise SourceUnavailable(f"{self.name}: OpenFIGI HTTP {exc.code}{hint}; re-run to resume") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            _write_cache(path, cache)
            raise SourceUnavailable(f"{self.name}: OpenFIGI request failed ({exc}); re-run to resume") from exc
        _write_cache(path, cache)
        return [path]

    def build(self, home: DataHome) -> list[Path]:
        path = self._cache_path(home)
        if not path.exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({path}); run with a universe first")
        rows = []
        for fid, e in sorted(_read_cache(path).items()):
            r = e.get("result") or {}
            rows.append(
                {
                    "firm_id": fid,
                    "figi": r.get("figi"),
                    "composite_figi": r.get("compositeFIGI"),
                    "share_class_figi": r.get("shareClassFIGI"),
                    "ticker": r.get("ticker"),
                    "exch_code": r.get("exchCode"),
                    "name": r.get("name"),
                    "market_sector": r.get("marketSector"),
                    "security_type": r.get("securityType2") or r.get("securityType"),
                    "n_candidates": e.get("n_candidates", 0),
                    "status": e.get("status"),
                }
            )
        table = pd.DataFrame(rows)
        written = [write_table_file(table, home.processed / self.outputs[0])]
        matched = table[table["composite_figi"].notna()][["firm_id", "composite_figi"]].rename(
            columns={"composite_figi": "figi"}
        )
        if not matched.empty:
            written.append(upsert_firms(home, matched))
        return written


__all__ = [
    "GLEIFLEI",
    "OpenFIGI",
    "clean_lei",
    "normalize_name",
    "parse_gleif_record",
    "pick_exact_name_match",
    "pick_figi",
    "upsert_firms",
    "upsert_links",
]
