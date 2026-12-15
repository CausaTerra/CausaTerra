"""
causaterra.warehouse.osi
`osi_emissions` (`tier="scoped"`, `redistribution="open"`): company-reported Scope 1, 2 and 3 emissions and Scope 3
category detail from the Open Sustainability Index (OSI, opensustainabilityindex.org), a crowd-sourced registry whose
site states "Licensed under CC BY-SA 4.0" (read 2026-12-16). Share-alike: a deposit that adapts these values must carry
the same licence. Each row keeps OSI's `source_emission_link`, the company document the value was taken from.

Firms are linked by exact LEI where OSI's company list carries one, else by a unique exact normalised name (no substring
or fuzzy matching, unlike SP10); a name shared by several OSI companies is reported `ambiguous`.

Credentials: `OSI_API_KEY`, a personal key (OSI's API page says to ask them for one). Unlike SP10 there is no fallback to
the shared `demo` key. The key goes in the request URL, as the API requires; it is never written to disk, logged or put
in a message (errors name only the HTTP status).

Fetching: the company list is read on every run, as one request (the API's pagination is not documented, so a list that
fills the request limit is reported by `listing_complete=False`). A company's record is downloaded once; it is
downloaded again only with `refresh`, or when the list entry carries an `updated_at` that changed. Records are saved as they
arrive. A rate limit (HTTP 429) or any other HTTP or network error stops the run at once with no retry, progress is kept,
and the next run resumes.

Values are kept as delivered. Deliberate differences from SP10 script 10: Scope 2 location-based takes `scope_2_location_based`
and falls back to `scope_2` only when it is missing (SP10's `or` also replaced a reported 0), and no company is matched by
substring.
"""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited, _text, _universe_rows, clean_lei, normalize_name

BASE = "https://api.opensustainabilityindex.org/v1"
LIMIT = 1000  # the one list request, as in SP10 script 10


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _first(*vals: Any) -> Any:
    return next((v for v in vals if v is not None), None)


def match_osi(uni: pd.DataFrame, companies: list[dict[str, Any]]) -> pd.DataFrame:
    """Universe -> OSI companies: exact LEI, else unique exact normalised name. Returns `firm_id, osi_slug, match, ...`."""
    by_lei: dict[str, list[dict[str, Any]]] = {}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for c in companies:
        lei_c = clean_lei(c.get("lei"))
        if lei_c:
            by_lei.setdefault(lei_c, []).append(c)
        n = normalize_name(c.get("company_name") or "")
        if n:
            by_name.setdefault(n, []).append(c)
    rows = []
    for _, row in uni.iterrows():
        hit, match = None, "unmatched"
        lei = clean_lei(_text(row, "lei")) or ""
        name = normalize_name(_text(row, "name") or _text(row, "company_hint") or "")
        for kind, hits in (("lei", by_lei.get(lei, []) if lei else []), ("name_exact", by_name.get(name, []) if name else [])):
            if len(hits) == 1:
                hit, match = hits[0], kind
                break
            if len(hits) > 1:
                match = "ambiguous"
                break
        rows.append({"firm_id": str(row["firm_id"]), "osi_slug": hit.get("slug") if hit else None, "match": match,
                     "osi_name": hit.get("company_name") if hit else None, "lei": hit.get("lei") if hit else None})
    return pd.DataFrame(rows)


def parse_company(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`(panel rows, Scope 3 category rows)` for one company record (`payload["data"]`), one panel row per emissions entry."""
    comp = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    panel, cats = [], []
    for em in comp.get("emissions") or []:
        if not isinstance(em, dict) or not em.get("year"):
            continue
        try:
            year = int(em["year"])
        except (TypeError, ValueError):
            continue
        cat_sum, n_cats = 0.0, 0
        for k in range(1, 16):
            val = _num(em.get(f"cat_{k}"))
            if val is not None:
                cat_sum += val
                n_cats += 1
                cats.append({"year": year, "cat_num": k, "emissions_tco2e": val})
        s3 = _num(em.get("total_scope_3"))
        panel.append({
            "year": year,
            "lei": comp.get("lei"),
            "osi_scope1": _num(em.get("scope_1")),
            "osi_scope2_lb": _num(_first(em.get("scope_2_location_based"), em.get("scope_2"))),
            "osi_scope2_mb": _num(em.get("scope_2_market_based")),
            "osi_scope3": s3 if s3 is not None else (cat_sum if n_cats else None),
            "osi_n_cats": n_cats,
            "osi_ghg_standard": em.get("ghg_standard"),
            "osi_source_url": em.get("source_emission_link"),
        })
    return panel, cats


@register_source
class OSIEmissions(_RateLimited):
    name = "osi_emissions"
    provider = "Open Sustainability Index, api.opensustainabilityindex.org (crowd-sourced)"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "CC BY-SA 4.0 (share-alike), as stated on opensustainabilityindex.org"
    attribution = "Open Sustainability Index (opensustainabilityindex.org), CC BY-SA 4.0; the original document is in osi_source_url"
    redistribution = "open"
    tier = "scoped"
    credentials = ("OSI_API_KEY",)
    # Distinct from the legacy `osi_firm_year_panel` / `osi_scope3_categories` names the carbon-accounting recipe reads.
    outputs = ("osi_emissions_crosswalk.parquet", "osi_emissions_panel.parquet", "osi_emissions_scope3.parquet")
    min_interval = 0.3

    def _dir(self, home: DataHome) -> Path:
        return home.raw(self.name)

    def _get(self, key: str, path: str, params: dict[str, str], saved: str) -> bytes:
        """One request, no retry. Any failure stops the run; the message never contains the URL (it holds the key)."""
        self._throttle()
        url = f"{BASE}{path}?{urllib.parse.urlencode({**params, 'api-key': key})}"
        try:
            return http.get_bytes(url, timeout=60, headers={"Accept": "application/json"})
        except urllib.error.HTTPError as exc:
            hint = {429: "rate limited", 402: "payment or quota required", 401: "key not accepted; check OSI_API_KEY", 403: "access denied"}.get(exc.code, "server error")
            raise SourceUnavailable(f"{self.name}: HTTP {exc.code} ({hint}); stopped, {saved}; re-run to resume") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}); stopped, {saved}; re-run to resume") from None

    @staticmethod
    def _write_gz(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(gzip.compress(data, mtime=0))
        tmp.replace(path)

    @staticmethod
    def _state(raw: Path) -> dict[str, Any]:
        p = raw / "state.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"companies": {}}

    @staticmethod
    def _save_state(raw: Path, state: dict[str, Any]) -> None:
        raw.mkdir(parents=True, exist_ok=True)
        tmp = raw / "state.json.part"
        tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        tmp.replace(raw / "state.json")

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        key = self.require(home)["OSI_API_KEY"]
        uni = _universe_rows(self, home)
        raw = self._dir(home)
        state = self._state(raw)
        body = self._get(key, "/companies", {"limit": str(LIMIT)}, "company list not read")
        try:
            listing = json.loads(body)
            companies = [c for c in listing["data"] if isinstance(c, dict)]
        except (ValueError, KeyError, TypeError):
            raise SourceUnavailable(f"{self.name}: unexpected company list response; stopped, nothing saved") from None
        state["listing_complete"] = len(companies) < LIMIT
        written: list[Path] = []
        self._write_gz(raw / "companies.json.gz", json.dumps(companies, sort_keys=True).encode("utf-8"))
        written.append(raw / "companies.json.gz")
        cw = match_osi(uni, companies)
        (raw / "crosswalk.json").write_text(cw.to_json(orient="records", force_ascii=False), encoding="utf-8")
        written.append(raw / "crosswalk.json")
        stamps = {str(c.get("slug")): str(c.get("updated_at")) for c in companies if c.get("slug")}
        new = 0
        try:
            for slug in sorted({str(s) for s in cw["osi_slug"].dropna()}):
                path = raw / "history" / f"{urllib.parse.quote(slug, safe='')}.json.gz"
                stamp = stamps.get(slug)
                if path.exists() and not refresh and (stamp in (None, "None") or state["companies"].get(slug) == stamp):
                    written.append(path)
                    continue
                data = self._get(key, f"/companies/{urllib.parse.quote(slug, safe='')}", {}, f"{new} new records saved")
                try:
                    if not isinstance(json.loads(data).get("data"), dict):
                        raise ValueError
                except (ValueError, AttributeError):
                    raise SourceUnavailable(f"{self.name}: unexpected response for {slug}; stopped, {new} new records saved; re-run to resume") from None
                self._write_gz(path, data)
                written.append(path)
                state["companies"][slug] = stamp
                new += 1
                self._save_state(raw, state)
        finally:
            self._save_state(raw, state)
        written.append(raw / "state.json")
        return written

    def build(self, home: DataHome) -> list[Path]:
        raw = self._dir(home)
        if not (raw / "crosswalk.json").exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); run with a universe first")
        cw = pd.read_json(raw / "crosswalk.json", orient="records", dtype={"firm_id": str, "lei": str, "osi_slug": str})
        cw["firm_id"] = cw["firm_id"].astype(str)
        panel_rows: list[dict[str, Any]] = []
        cat_rows: list[dict[str, Any]] = []
        status = []
        for fid, slug in zip(cw["firm_id"], cw["osi_slug"], strict=True):
            path = raw / "history" / f"{urllib.parse.quote(str(slug), safe='')}.json.gz" if pd.notna(slug) else None
            ok = path is not None and path.exists()
            status.append("ok" if ok else ("unmatched" if pd.isna(slug) else "not_fetched"))
            if ok:
                p, c = parse_company(json.loads(gzip.decompress(path.read_bytes())))
                panel_rows += [{"firm_id": fid, "osi_slug": slug, **r} for r in p]
                cat_rows += [{"firm_id": fid, "osi_slug": slug, **r} for r in c]
        cw["history_status"] = status
        state = self._state(raw)
        cw["listing_complete"] = state.get("listing_complete")
        return [
            write_table_file(cw, home.processed / self.outputs[0]),
            write_table_file(pd.DataFrame(panel_rows), home.processed / self.outputs[1]),
            write_table_file(pd.DataFrame(cat_rows), home.processed / self.outputs[2]),
        ]


__all__ = ["OSIEmissions", "match_osi", "parse_company"]
