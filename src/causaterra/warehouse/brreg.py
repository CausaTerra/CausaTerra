"""
causaterra.warehouse.brreg
`no_brreg_accounts` (`tier="scoped"`, `redistribution="open"`): Norwegian firms from the Brønnøysund Register Centre's open APIs,
no key needed. For each firm of the universe it fetches the unit record (Enhetsregisteret: name, organisation form, NACE code,
employees, group membership, bankruptcy and liquidation flags, latest filed accounts year) and the key figures of its annual accounts
(Regnskapsregisteret: balance sheet, income statement, accounting standard, currency), consolidated and company accounts.

Terms (brreg.no "Datasets and API", read 2026-12-16): the datasets follow the Norwegian Licence for Open Government Data (NLOD); no
registration is needed. The page does not name the NLOD version. NLOD asks for the source to be credited and the licence named. Credit:
"Contains data under the Norwegian licence for Open Government Data (NLOD) distributed by the Brønnøysund Register Centre."

What the accounts API gives (same page): key figures of the annual accounts submitted over the last three years, by organisation
number, for organisations that use the standard format of the Accounting Act; banks, insurers and other special formats are not
included (the API answers HTTP 500 "oppstillingsplan ... ikke stottet (BANK)", which is recorded as `unsupported_layout`, not as a failure).
Older years are only available as PDF copies, which this source does not read. Rate limits per IP address: 30 requests per 30 seconds,
300 per 10 minutes, 15,000 per 12 hours; the register recommends one request at a time about 3 seconds apart, which is what this does.

Firms are linked by an organisation number in the universe (`org_number`, `organisasjonsnummer`, `orgnr`: nine digits) and otherwise by
a unique exact normalised name among the register's name-search hits; a name shared by several units is `ambiguous`, not linked.
Amounts are in the account's own currency (`currency`; Equinor reports in USD), not converted.

Stopping and resuming: each answer is saved as it arrives. A 404 (no accounts or no such unit) is recorded and is not an error; any other HTTP
error, a network failure or an answer that is not JSON stops the run at once, without retrying, with what is saved kept; a re-run
continues. Messages carry the status only.
"""

from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited, _universe_rows, normalize_name

BASE = "https://data.brreg.no"
ORGNR_COLUMNS = ("org_number", "organisasjonsnummer", "orgnr", "org_nr")
ACCOUNT_FIELDS = {
    "assets": "eiendeler.sumEiendeler", "current_assets": "eiendeler.omloepsmidler.sumOmloepsmidler", "fixed_assets": "eiendeler.anleggsmidler.sumAnleggsmidler",
    "cash": "eiendeler.sumBankinnskuddOgKontanter", "equity_and_liabilities": "egenkapitalGjeld.sumEgenkapitalGjeld", "equity": "egenkapitalGjeld.egenkapital.sumEgenkapital",
    "liabilities": "egenkapitalGjeld.gjeldOversikt.sumGjeld", "short_term_liabilities": "egenkapitalGjeld.gjeldOversikt.kortsiktigGjeld.sumKortsiktigGjeld",
    "long_term_liabilities": "egenkapitalGjeld.gjeldOversikt.langsiktigGjeld.sumLangsiktigGjeld",
    "revenue": "resultatregnskapResultat.driftsresultat.driftsinntekter.sumDriftsinntekter", "operating_costs": "resultatregnskapResultat.driftsresultat.driftskostnad.sumDriftskostnad",
    "operating_result": "resultatregnskapResultat.driftsresultat.driftsresultat", "net_financial": "resultatregnskapResultat.finansresultat.nettoFinans",
    "pretax_result": "resultatregnskapResultat.ordinaertResultatFoerSkattekostnad", "tax": "resultatregnskapResultat.ordinaertResultatSkattekostnad",
    "net_income": "resultatregnskapResultat.aarsresultat",
}
ACCOUNT_COLUMNS = ["org_number", "firm_id", "account_id", "journal_no", "basis", "fiscal_year", "period_start", "period_end", "currency", "standard", "small_company",
                   "layout", "audited", "wind_up", *ACCOUNT_FIELDS, "preferred"]
CROSSWALK_COLUMNS = ["firm_id", "org_number", "match", "name_query", "unit_name", "org_form", "nace1", "nace1_text", "employees", "in_group", "bankrupt",
                     "under_liquidation", "latest_accounts_year", "sector_code", "registered", "accounts_status"]


def digits(value: object) -> str | None:
    s = re.sub(r"\D", "", str(value)) if value is not None and not (isinstance(value, float) and pd.isna(value)) else ""
    return s if len(s) == 9 else None


def _get(d: dict, path: str) -> Any:
    cur: Any = d
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def parse_accounts(items: list[dict], *, firm_id: str | None = None) -> list[dict]:
    rows = []
    for a in items:
        period = a.get("regnskapsperiode") or {}
        end = period.get("tilDato")
        rows.append({
            "org_number": _get(a, "virksomhet.organisasjonsnummer"), "firm_id": firm_id, "account_id": a.get("id"), "journal_no": a.get("journalnr"),
            "basis": {"KONSERN": "consolidated", "SELSKAP": "company"}.get(a.get("regnskapstype"), a.get("regnskapstype")),
            "fiscal_year": int(end[:4]) if end else None, "period_start": period.get("fraDato"), "period_end": end, "currency": a.get("valuta"),
            "standard": _get(a, "regnkapsprinsipper.regnskapsregler"), "small_company": _get(a, "regnkapsprinsipper.smaaForetak"),
            "layout": a.get("oppstillingsplan"), "audited": (None if _get(a, "revisjon.ikkeRevidertAarsregnskap") is None else not _get(a, "revisjon.ikkeRevidertAarsregnskap")),
            "wind_up": a.get("avviklingsregnskap"), **{k: _get(a, p) for k, p in ACCOUNT_FIELDS.items()},
        })
    return rows


def parse_unit(u: dict) -> dict:
    return {"unit_name": u.get("navn"), "org_form": _get(u, "organisasjonsform.kode"), "nace1": _get(u, "naeringskode1.kode"), "nace1_text": _get(u, "naeringskode1.beskrivelse"),
            "employees": u.get("antallAnsatte"), "in_group": u.get("erIKonsern"), "bankrupt": u.get("konkurs"),
            "under_liquidation": bool(u.get("underAvvikling") or u.get("underTvangsavviklingEllerTvangsopplosning")),
            "latest_accounts_year": u.get("sisteInnsendteAarsregnskap"), "sector_code": _get(u, "institusjonellSektorkode.kode"), "registered": u.get("registreringsdatoEnhetsregisteret")}


def match_name(name: str, hits: list[dict]) -> tuple[str, str | None]:
    """`(status, org number)`: a unique exact normalised-name hit, else `ambiguous` or `none`."""
    want = normalize_name(name)
    found = {h["organisasjonsnummer"] for h in hits if want and normalize_name(h.get("navn")) == want and h.get("organisasjonsnummer")}
    if len(found) == 1:
        return "name_exact", next(iter(found))
    return ("ambiguous" if found else "none"), None


@register_source
class NOBrregAccounts(_RateLimited):
    name = "no_brreg_accounts"
    provider = "Brønnøysund Register Centre (Norway): Enhetsregisteret and Regnskapsregisteret open APIs"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "Norwegian Licence for Open Government Data (NLOD), as stated on brreg.no (read 2026-12-16; version not named)"
    attribution = "Contains data under the Norwegian licence for Open Government Data (NLOD) distributed by the Brønnøysund Register Centre"
    redistribution = "open"
    tier = "scoped"
    outputs = ("no_brreg_crosswalk.parquet", "no_brreg_accounts.parquet")
    min_interval = 3.0  # the register's own recommendation, which stays inside all three of its rate limits

    # -- requests
    def _fetch_json(self, path: str, saved: str, *, params: dict[str, object] | None = None, tolerate: tuple[int, ...] = (404,)) -> Any:
        """The parsed answer, or None for a tolerated status (404). A bank-layout 500 is returned as `"unsupported_layout"`."""
        self._throttle()
        url = f"{BASE}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
        try:
            body = http.get_bytes(url, timeout=60, headers={"Accept": "application/json"})
        except urllib.error.HTTPError as exc:
            if exc.code in tolerate:
                return None
            if exc.code == 500:
                try:
                    text = exc.read().decode("utf-8", "ignore")
                except Exception:  # noqa: BLE001
                    text = ""
                if "oppstillingsplan" in text and "ikke" in text:
                    return "unsupported_layout"
            raise SourceUnavailable(f"{self.name}: HTTP {exc.code}; stopped, {saved}; re-run to resume") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}); stopped, {saved}; re-run to resume") from None
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise SourceUnavailable(f"{self.name}: the answer was not JSON; stopped, {saved}") from None

    @staticmethod
    def _write_gz(path: Path, obj: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(gzip.compress(json.dumps(obj).encode("utf-8"), mtime=0))
        tmp.replace(path)

    @staticmethod
    def _save_state(raw: Path, state: dict) -> None:
        raw.mkdir(parents=True, exist_ok=True)
        tmp = raw / "state.json.part"
        tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        tmp.replace(raw / "state.json")

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        uni = _universe_rows(self, home)
        raw = home.raw(self.name)
        sp = raw / "state.json"
        state = {"links": {}, "accounts": {}, "units": {}} if refresh or not sp.exists() else json.loads(sp.read_text(encoding="utf-8"))
        org_col = next((c for c in ORGNR_COLUMNS if c in uni.columns), None)
        written: list[Path] = []
        try:
            for r in uni.itertuples(index=False):
                fid = str(r.firm_id)
                if fid in state["links"] and state["links"][fid].get("name_query") == str(getattr(r, "name", "") or ""):
                    continue
                org = digits(getattr(r, org_col, None)) if org_col else None
                name = str(getattr(r, "name", "") or "")
                if org:
                    state["links"][fid] = {"org_number": org, "match": "org_number", "name_query": name}
                elif name.strip():
                    hits = self._fetch_json("/enhetsregisteret/api/enheter", f"{len(state['accounts'])} accounts saved", params={"navn": name, "size": 20})
                    emb = (hits or {}).get("_embedded", {}).get("enheter", []) if isinstance(hits, dict) else []
                    status, org = match_name(name, emb)
                    state["links"][fid] = {"org_number": org, "match": status, "name_query": name}
                else:
                    state["links"][fid] = {"org_number": None, "match": "none", "name_query": name}
            for org in sorted({v["org_number"] for v in state["links"].values() if v.get("org_number")}):
                saved = f"{len(state['accounts'])} organisations saved"
                if org not in state["units"] or not (raw / "units" / f"{org}.json.gz").exists():
                    unit = self._fetch_json(f"/enhetsregisteret/api/enheter/{org}", saved)
                    self._write_gz(raw / "units" / f"{org}.json.gz", unit)
                    state["units"][org] = "ok" if unit else "not_found"
                if org not in state["accounts"] or not (raw / "accounts" / f"{org}.json.gz").exists():
                    acc = self._fetch_json(f"/regnskapsregisteret/regnskap/{org}", saved)
                    status = "unsupported_layout" if acc == "unsupported_layout" else ("ok" if acc else "none")
                    self._write_gz(raw / "accounts" / f"{org}.json.gz", acc if isinstance(acc, list) else [])
                    state["accounts"][org] = status
                    written.append(raw / "accounts" / f"{org}.json.gz")
        finally:
            self._save_state(raw, state)  # whatever happened above, what was fetched is recorded
        return written or [sp]

    def build(self, home: DataHome) -> list[Path]:
        raw = home.raw(self.name)
        if not (raw / "state.json").exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); run with a universe first")
        state = json.loads((raw / "state.json").read_text(encoding="utf-8"))
        rows, acc_rows = [], []
        firm_of: dict[str, str] = {}
        for fid, link in sorted(state["links"].items()):
            org = link.get("org_number")
            row = {"firm_id": fid, "org_number": org, "match": link["match"], "name_query": link.get("name_query"), "accounts_status": state["accounts"].get(org) if org else None}
            unit_path = raw / "units" / f"{org}.json.gz" if org else None
            unit = json.loads(gzip.decompress(unit_path.read_bytes()).decode("utf-8")) if unit_path is not None and unit_path.exists() else None
            row.update(parse_unit(unit) if isinstance(unit, dict) else {})
            rows.append(row)
            if org:
                firm_of.setdefault(org, fid)
        for org in sorted(state["accounts"]):
            p = raw / "accounts" / f"{org}.json.gz"
            if p.exists():
                acc_rows += parse_accounts(json.loads(gzip.decompress(p.read_bytes()).decode("utf-8")), firm_id=firm_of.get(org))
        acc = pd.DataFrame(acc_rows, columns=ACCOUNT_COLUMNS[:-1])
        if len(acc):
            has_group = acc[acc.basis == "consolidated"][["org_number", "fiscal_year"]].drop_duplicates().assign(_g=True)
            acc = acc.merge(has_group, on=["org_number", "fiscal_year"], how="left")
            acc["preferred"] = (acc.basis == "consolidated") | acc["_g"].isna()  # the company accounts count only when there are no consolidated ones
            acc = acc.drop(columns="_g")
        else:
            acc["preferred"] = pd.Series(dtype=bool)
        acc = acc.drop_duplicates(["org_number", "account_id"]).sort_values(["org_number", "fiscal_year", "basis"]).reset_index(drop=True)
        return [write_table_file(pd.DataFrame(rows, columns=CROSSWALK_COLUMNS), home.processed / self.outputs[0]), write_table_file(acc[ACCOUNT_COLUMNS], home.processed / self.outputs[1])]


__all__ = ["NOBrregAccounts", "digits", "match_name", "parse_accounts", "parse_unit"]
