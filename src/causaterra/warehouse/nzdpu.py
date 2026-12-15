"""
causaterra.warehouse.nzdpu
`nzdpu_emissions` (`tier="scoped"`, `redistribution="fetch_only"`): company-reported Scope 1, 2 and 3 emissions, Scope 3
category detail and third-party assurance metadata from the Net-Zero Data Public Utility (NZDPU, climatedatautility.org).

NZDPU re-publishes company disclosures (largely CDP), whose terms are not verified for redistribution here, so the source
is `fetch_only` and, like `simfin_statements`, never writes into the open firm spine.

Firms are linked by exact LEI (only about 22% of NZDPU companies have a valid one), else by a unique exact normalised name (no substring or fuzzy
matching, unlike SP10); a name shared by several NZDPU companies is reported `ambiguous`.

Credentials: `NZDPU_TOKEN`, or `NZDPU_EMAIL` and `NZDPU_PASSWORD` (exchanged for a bearer token at `/token`). None of them,
and no token, is ever written to disk or put in a message.

Fetching: the company list (about 22 requests) is read on every run; a company's history is downloaded once and again only
when its `last_updated_on` in the list changes. Histories are saved as they arrive. A rate limit (HTTP 429) or any other HTTP
or network error stops the run at once with no retry, progress is kept, and the next run resumes.

Values: NZDPU marks empty fields with an em dash; those become missing, never zero. Emission figures are kept as delivered;
the submission's `units` object is kept as `units_raw` when it carries anything. Revisions are kept, not collapsed.
"""

from __future__ import annotations

import gzip
import json
import urllib.error
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited, _text, _universe_rows, clean_lei, normalize_name

BASE = "https://climatedatautility.org/wis"
PAGE = 1000
EMPTY = {"—", "-", "", "N/A", None}


def clean_num(val: Any) -> float | None:
    if val in EMPTY:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def clean_text(val: Any) -> str | None:
    return None if val in EMPTY else str(val)


def match_nzdpu(uni: pd.DataFrame, companies: dict[str, dict[str, Any]]) -> pd.DataFrame:
    """Universe -> NZDPU companies: exact LEI, else unique exact normalised name. Returns `firm_id, nzdpu_company_id, match, ...`."""
    by_lei: dict[str, list[str]] = {}
    by_name: dict[str, list[str]] = {}
    for cid, c in companies.items():
        lei_c = clean_lei(c.get("lei"))  # NZDPU marks a missing LEI with an em dash (about 78% of companies)
        if lei_c:
            by_lei.setdefault(lei_c, []).append(cid)
        n = normalize_name(c.get("company_name") or "")
        if n:
            by_name.setdefault(n, []).append(cid)
    rows = []
    for _, row in uni.iterrows():
        cid, match = None, "unmatched"
        lei = clean_lei(_text(row, "lei")) or ""
        name = normalize_name(_text(row, "name") or _text(row, "company_hint") or "")
        for kind, hits in (("lei", by_lei.get(lei, []) if lei else []), ("name_exact", by_name.get(name, []) if name else [])):
            if len(hits) == 1:
                cid, match = hits[0], kind
                break
            if len(hits) > 1:
                match = "ambiguous"
                break
        c = companies.get(cid, {}) if cid else {}
        rows.append({"firm_id": str(row["firm_id"]), "nzdpu_company_id": int(cid) if cid else None, "match": match,
                     "nzdpu_name": c.get("company_name"), "lei": c.get("lei"), "jurisdiction": c.get("jurisdiction"),
                     "sics_industry": c.get("sics_industry")})
    out = pd.DataFrame(rows)
    out["nzdpu_company_id"] = out["nzdpu_company_id"].astype("Int64")
    return out


def spend_share(method_list: Any, prim_pct: float | None) -> tuple[float | None, float | None, float | None]:
    """
    Share of a Scope 3 category's emissions calculated with the spend-based method: `(base, lower bound, upper bound)`.
    Ported from SP10 script 08. With explicit method percentages: spend, plus half of hybrid (base), spend only (lower),
    spend plus all hybrid (upper). Without them, from the method types named: spend only = 1; hybrid, or spend mixed with
    another method = the share not covered by primary data (base half of it); only other methods = 0; unknown = missing.
    """
    if not isinstance(method_list, list) or not method_list:
        return None, None, None
    types = " ".join(" ".join(str(v) for k, v in m.items() if k.endswith("_method_type")) for m in method_list if isinstance(m, dict)).lower()
    if "—" in types and len(types.replace("—", "").strip()) == 0:
        return None, None, None
    spend = hybrid = other = 0.0
    explicit = False
    for m in method_list:
        if not isinstance(m, dict):
            continue
        mtype = " ".join(str(v) for k, v in m.items() if k.endswith("_method_type")).lower()
        perc = next((clean_num(v) for k, v in m.items() if k.endswith("_method_perc")), None)
        if perc is not None:
            explicit = True
            if "spend" in mtype:
                spend += perc / 100.0
            elif "hybrid" in mtype:
                hybrid += perc / 100.0
            else:
                other += perc / 100.0
    if explicit and (spend + hybrid + other) > 0:
        return min(max(spend + 0.5 * hybrid, 0.0), 1.0), min(max(spend, 0.0), 1.0), min(max(spend + hybrid, 0.0), 1.0)
    has_spend, has_hybrid = "spend" in types, "hybrid" in types
    has_other = any(t in types for t in ("average-data", "average product", "asset-specific", "supplier", "fuel-based", "distance-based", "site-specific"))
    if has_spend and not (has_hybrid or has_other):
        return 1.0, 1.0, 1.0
    if has_hybrid or (has_spend and has_other):
        rem = 1.0 - min(max((prim_pct or 0.0) / 100.0, 0.0), 1.0)
        return 0.5 * rem, 0.0, rem
    if has_other and not has_spend:
        return 0.0, 0.0, 0.0
    return None, None, None


def parse_history(history: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`(panel rows, Scope 3 category rows)` for one company's history, one panel row per disclosure revision."""
    panel, cats = [], []
    for entry in history.get("history") or []:
        sub = entry.get("submission") or {}
        vals = sub.get("values") or {}
        ry = entry.get("reporting_year") or vals.get("reporting_year")
        key = {"reporting_year": ry, "disclosure_source": sub.get("disclosure_source"), "revision": sub.get("revision")}
        verifs = vals.get("verif_emissions_dict")
        v0 = verifs[0] if isinstance(verifs, list) and verifs and isinstance(verifs[0], dict) else {}
        w_base = w_lb = w_ub = w_den = 0.0
        n_rel = n_not = 0
        for k in range(1, 16):
            rel = clean_text(vals.get(f"s3_ghgp_c{k}_emissions_relevancy"))
            em = clean_num(vals.get(f"total_s3_ghgp_c{k}_emissions_ghg"))
            prim = clean_num(vals.get(f"s3_ghgp_c{k}_emissions_primary_data"))
            mlist = vals.get(f"s3_ghgp_c{k}_emissions_method_dict")
            sb, sl, su = spend_share(mlist, prim)
            rs = (rel or "").lower()
            if "relevant" in rs and "not" not in rs and em is not None:
                n_rel += 1
            elif "not relevant" in rs:
                n_not += 1
            if em is not None and sb is not None:
                w_base, w_lb, w_ub, w_den = w_base + em * sb, w_lb + em * sl, w_ub + em * su, w_den + em
            if em is not None or rel:
                methods = [clean_text(t) for m in (mlist if isinstance(mlist, list) else []) if isinstance(m, dict)
                           for kk, t in m.items() if kk.endswith("_method_type")]
                cats.append({**key, "category": k, "relevancy": rel, "emissions_ghg": em, "primary_data_pct": prim,
                             "method_types": "; ".join(t for t in methods if t) or None,
                             "spend_share_base": sb, "spend_share_lb": sl, "spend_share_ub": su})
        units = sub.get("units") if isinstance(sub.get("units"), dict) else {}
        panel.append({
            **key,
            "filing_year": clean_num(vals.get("filing_year")),
            "status": sub.get("status"),
            "period_start": clean_text(vals.get("date_start_reporting_year")),
            "period_end": clean_text(vals.get("date_end_reporting_year")),
            "s1_ghg": clean_num(vals.get("total_s1_emissions_ghg")),
            "s2_lb_ghg": clean_num(vals.get("total_s2_lb_emissions_ghg")),
            "s2_mb_ghg": clean_num(vals.get("total_s2_mb_emissions_ghg")),
            "s3_ghg": clean_num(vals.get("total_s3_emissions_ghg")),
            "spend_share_base": (w_base / w_den) if w_den > 0 else None,
            "spend_share_lb": (w_lb / w_den) if w_den > 0 else None,
            "spend_share_ub": (w_ub / w_den) if w_den > 0 else None,
            "n_cats_relevant": n_rel, "n_cats_not_relevant": n_not,
            "n_verif_entries": len(verifs) if isinstance(verifs, list) else 0,
            "assur_provider": clean_text(v0.get("verif_emissions_provider")),
            "assur_standard": clean_text(v0.get("verif_emissions_standard")),
            "assur_level": clean_text(v0.get("verif_emissions_level_of_assurance")),
            "assur_scopes": clean_text(v0.get("verif_emissions_cvg_scope")),
            "assur_s1_pct": clean_num(v0.get("perc_s1_emissions_verif")),
            "assur_s2_pct": clean_num(v0.get("perc_s2_emissions_verif")),
            "assur_s3_pct": clean_num(v0.get("perc_s3_emissions_verif")),
            "units_raw": json.dumps({k: v for k, v in units.items() if v}, sort_keys=True) if any(units.values()) else None,
        })
    return panel, cats


@register_source
class NZDPUEmissions(_RateLimited):
    name = "nzdpu_emissions"
    provider = "Net-Zero Data Public Utility (NZDPU), climatedatautility.org/wis"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "NZDPU terms of use; re-publishes company disclosures (largely CDP); redistribution not verified"
    attribution = "Net-Zero Data Public Utility; the original disclosure source is in the disclosure_source column"
    redistribution = "fetch_only"
    tier = "scoped"
    credentials = ()  # NZDPU_TOKEN, or NZDPU_EMAIL + NZDPU_PASSWORD: resolved in `_login`
    # Distinct from the legacy `nzdpu_firm_year_panel` / `nzdpu_scope3_categories` names the carbon-accounting recipe reads, so
    # registering this source does not change that recipe's licence verdict until it is deliberately pointed here.
    outputs = ("nzdpu_emissions_crosswalk.parquet", "nzdpu_emissions_panel.parquet", "nzdpu_emissions_scope3.parquet")
    min_interval = 0.3
    save_every: ClassVar[int] = 25

    def _dir(self, home: DataHome) -> Path:
        return home.raw(self.name)

    def _login(self, home: DataHome) -> str:
        tok = home.credential("NZDPU_TOKEN")
        if tok:
            return tok.removeprefix("Bearer ").strip()
        email, pw = home.credential("NZDPU_EMAIL"), home.credential("NZDPU_PASSWORD")
        if not (email and pw):
            raise SourceUnavailable(f"{self.name}: set NZDPU_TOKEN, or NZDPU_EMAIL and NZDPU_PASSWORD, in the environment or {home.root / '.env'}")
        try:
            body = http.post_form(f"{BASE}/token", {"username": email, "password": pw}, timeout=60)
        except urllib.error.HTTPError as exc:
            raise SourceUnavailable(f"{self.name}: login refused (HTTP {exc.code}); check NZDPU_EMAIL and NZDPU_PASSWORD") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{self.name}: login failed ({type(exc).__name__}); re-run later") from exc
        token = body.get("access_token") or body.get("token") if isinstance(body, dict) else None
        if not token:
            raise SourceUnavailable(f"{self.name}: login returned no token")
        return str(token)

    def _get(self, session: dict[str, Any], path: str, saved: str) -> bytes:
        """One request, no retry (a lapsed token is renewed once): any failure stops the run with `saved` progress kept."""
        for attempt in (0, 1):
            self._throttle()
            try:
                return http.get_bytes(f"{BASE}{path}", timeout=120, headers={"Authorization": f"Bearer {session['token']}", "Accept": "application/json"})
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and attempt == 0:
                    session["token"] = self._login(session["home"])
                    continue
                hint = {429: "rate limited", 402: "payment or quota required", 401: "login not accepted", 403: "access denied"}.get(exc.code, "server error")
                raise SourceUnavailable(f"{self.name}: HTTP {exc.code} ({hint}); stopped, {saved}; re-run to resume") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}); stopped, {saved}; re-run to resume") from exc
        raise AssertionError("unreachable")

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
        uni = _universe_rows(self, home)
        session = {"home": home, "token": self._login(home)}
        raw = self._dir(home)
        state = self._state(raw)
        written: list[Path] = []
        companies: dict[str, dict[str, Any]] = {}
        start, total = 0, None
        while total is None or start < total:  # the company list: read in full on every run
            page = json.loads(self._get(session, f"/coverage/companies?start={start}&limit={PAGE}", "company list not complete"))
            total = int(page.get("total", 0))
            for item in page.get("items") or []:
                for cid, body in item.items():
                    if isinstance(body, dict):
                        companies[str(cid)] = body
            start += PAGE
        self._write_gz(raw / "companies.json.gz", json.dumps(companies, sort_keys=True).encode("utf-8"))
        written.append(raw / "companies.json.gz")
        cw = match_nzdpu(uni, companies)
        (raw / "crosswalk.json").write_text(cw.to_json(orient="records", force_ascii=False), encoding="utf-8")
        written.append(raw / "crosswalk.json")
        new = 0
        try:
            for cid in sorted({str(int(c)) for c in cw["nzdpu_company_id"].dropna()}, key=int):
                path = raw / "history" / f"{cid}.json.gz"
                stamp = str(companies[cid].get("last_updated_on"))
                if path.exists() and state["companies"].get(cid) == stamp and not refresh:
                    written.append(path)
                    continue
                body = self._get(session, f"/coverage/companies/{cid}/history", f"{new} new histories saved")
                try:
                    if not isinstance(json.loads(body), dict):
                        raise ValueError
                except ValueError as exc:
                    raise SourceUnavailable(f"{self.name}: unexpected response for company {cid}; stopped, {new} new histories saved; re-run to resume") from exc
                self._write_gz(path, body)
                written.append(path)
                state["companies"][cid] = stamp
                new += 1
                if new % self.save_every == 0:
                    self._save_state(raw, state)
        finally:
            self._save_state(raw, state)
        written.append(raw / "state.json")
        return written

    def build(self, home: DataHome) -> list[Path]:
        raw = self._dir(home)
        if not (raw / "crosswalk.json").exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); run with a universe first")
        cw = pd.read_json(raw / "crosswalk.json", orient="records", dtype={"firm_id": str, "lei": str})
        cw["firm_id"] = cw["firm_id"].astype(str)
        cw["nzdpu_company_id"] = cw["nzdpu_company_id"].astype("Int64")
        panel_rows: list[dict[str, Any]] = []
        cat_rows: list[dict[str, Any]] = []
        have = []
        for fid, cid in zip(cw["firm_id"], cw["nzdpu_company_id"], strict=True):
            path = raw / "history" / f"{int(cid)}.json.gz" if pd.notna(cid) else None
            ok = path is not None and path.exists()
            have.append("ok" if ok else ("unmatched" if pd.isna(cid) else "not_fetched"))
            if ok:
                p, c = parse_history(json.loads(gzip.decompress(path.read_bytes())))
                panel_rows += [{"firm_id": fid, "nzdpu_company_id": int(cid), **r} for r in p]
                cat_rows += [{"firm_id": fid, "nzdpu_company_id": int(cid), **r} for r in c]
        cw["history_status"] = have
        return [
            write_table_file(cw, home.processed / self.outputs[0]),
            write_table_file(pd.DataFrame(panel_rows), home.processed / self.outputs[1]),
            write_table_file(pd.DataFrame(cat_rows), home.processed / self.outputs[2]),
        ]


__all__ = ["NZDPUEmissions", "match_nzdpu", "parse_history", "spend_share"]
