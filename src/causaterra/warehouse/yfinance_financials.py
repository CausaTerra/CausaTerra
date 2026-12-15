"""
causaterra.warehouse.yfinance_financials
`yfinance_financials` (`tier="scoped"`, `redistribution="fetch_only"`): firm-year financial controls from Yahoo Finance through the
`yfinance` package: total assets, debt, book equity, net income, revenue, capex, R&D, market capitalisation, and the ratios built
from them (ROA, leverage, capex and R&D intensity, Tobin's Q, annualised equity volatility). One row per ticker and fiscal year.

Terms: yfinance's own notice says Yahoo's API is for personal use and that Yahoo's terms govern use of the downloaded data; Yahoo
does not grant redistribution, so this source is `fetch_only`: it is built on the machine of whoever runs it and is left out of a
public deposit (`--public-deposit` skips `fetch_only` sources). A study that publishes results from it should say so.

The arithmetic is SP10 script 02's. Differences, all deliberate:
- One ticker at a time, one request group about every 1.5 seconds, no threads, no retries and no jitter loops. A rate-limit answer
  (HTTP 429, `YFRateLimitError`) stops the run; tickers already saved are kept and a re-run resumes with the rest.
- Each ticker's statements and monthly prices are saved as received (`raw/yfinance_financials/<ticker>.json.gz`), so the table
  is rebuilt offline and the fetch date is on record. Yahoo changes what it returns over time, so a later fetch can differ.
- A ticker that returns no statements is written as a row with `status="ok_no_statements"` but is asked for again on the next run
  (yfinance can return empty frames when throttled); `refresh` re-fetches everything.
- Tickers that fail with another error are listed in `state.json` and retried on the next run; nothing is filled in.

The universe needs a `ticker` column; `jurisdiction`, `sector`, `cohort_role` and `company_hint` are carried along when present.
"""

from __future__ import annotations

import gzip
import json
import math
import re
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited

META_COLUMNS = ("jurisdiction", "sector", "cohort_role")
ROW_COLUMNS = [
    "ticker", "jurisdiction", "sector", "cohort_role", "shortName", "currency", "fiscal_year", "period_end", "marketCap", "totalAssets", "totalDebt",
    "bookEquity", "netIncome", "totalRevenue", "capEx", "rndExpense", "roa", "leverage", "capex_intensity", "rnd_intensity", "tobins_q",
    "ann_equity_vol_5y", "ann_equity_vol_yr", "status",
]


# ----------------------------------------------------------------------------- (de)serialising statements
def frame_to_dict(df: pd.DataFrame | None) -> dict | None:
    if df is None or df.empty:
        return None
    data = [[None if (isinstance(v, float) and math.isnan(v)) or v is pd.NA else (v.item() if hasattr(v, "item") else v) for v in row] for row in df.to_numpy()]
    return {"index": [str(i) for i in df.index], "columns": [_local(c) for c in df.columns], "data": data}


def dict_to_frame(d: dict | None) -> pd.DataFrame | None:
    if not d:
        return None
    return pd.DataFrame(d["data"], index=d["index"], columns=[pd.Timestamp(c) for c in d["columns"]], dtype=object)


def _local(ts: Any) -> str:
    """ISO text of the exchange-local wall time (Yahoo's price index carries a time zone; SP10 took years from the local date)."""
    return pd.Timestamp(ts).replace(tzinfo=None).isoformat()


def series_to_dict(s: pd.Series | None) -> dict | None:
    if s is None or len(s) == 0:
        return None
    return {"index": [_local(i) for i in s.index], "values": [None if pd.isna(v) else float(v) for v in s.to_numpy()]}


def dict_to_series(d: dict | None) -> pd.Series:
    if not d:
        return pd.Series(dtype=float)
    return pd.Series([float("nan") if v is None else v for v in d["values"]], index=pd.DatetimeIndex([pd.Timestamp(i) for i in d["index"]]), dtype=float)


# ----------------------------------------------------------------------------- SP10 script 02's arithmetic
def _col_val(df: pd.DataFrame | None, col: Any, keys: list[str]) -> float | None:
    if df is None or df.empty or col not in df.columns:
        return None
    for k in keys:
        if k in df.index:
            v = df.loc[k, col]
            if pd.notna(v):
                try:
                    f = float(v)
                    if not math.isnan(f):
                        return f
                except (TypeError, ValueError):
                    pass
    return None


def _year_end_price(close: pd.Series, year: int) -> float | None:
    sub = close[close.index.year == year].dropna() if len(close) else close
    return float(sub.iloc[-1]) if len(sub) else None


def financial_rows(record: dict) -> list[dict]:
    """The firm-year rows for one saved ticker record (`meta`, `info`, `balance_sheet`, `financials`, `cashflow`, `close`)."""
    meta, info = record["meta"], record.get("info") or {}
    sym = meta["ticker"]
    bs, fin, cf = (dict_to_frame(record.get(k)) for k in ("balance_sheet", "financials", "cashflow"))
    close = dict_to_series(record.get("close"))
    ret = close.pct_change().dropna() if len(close) > 2 else pd.Series(dtype=float)
    vol = float(ret.std() * (12 ** 0.5)) if len(ret) > 2 else None

    cols: list = []
    for stmt in (bs, fin, cf):
        if stmt is not None and not stmt.empty:
            for c in stmt.columns:
                if c not in cols:
                    cols.append(c)
    cols = sorted(cols, key=pd.Timestamp, reverse=True)
    base = {"ticker": sym, "jurisdiction": meta.get("jurisdiction"), "sector": meta.get("sector"), "cohort_role": meta.get("cohort_role"),
            "shortName": meta.get("company_hint"), "currency": info.get("currency")}
    mcap_info = info.get("marketCap")
    if not cols:
        return [{**base, "fiscal_year": None, "period_end": None, "marketCap": mcap_info, "ann_equity_vol_5y": vol, "ann_equity_vol_yr": vol, "status": "ok_no_statements"}]

    rows = []
    for idx, col in enumerate(cols):
        ts = pd.Timestamp(col)
        fy = int(ts.year)
        assets = _col_val(bs, col, ["Total Assets"])
        debt = _col_val(bs, col, ["Total Debt", "Long Term Debt"])
        book_eq = _col_val(bs, col, ["Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"])
        shares = _col_val(bs, col, ["Ordinary Shares Number", "Share Issued"]) or info.get("shares")
        net_inc = _col_val(fin, col, ["Net Income", "Net Income Common Stockholders"])
        rev = _col_val(fin, col, ["Total Revenue", "Operating Revenue"])
        capex = _col_val(cf, col, ["Capital Expenditure", "Capital Expenditures"])
        rnd = _col_val(fin, col, ["Research And Development", "Research Development"])
        yr_close = _year_end_price(close, fy)
        if idx == 0 and mcap_info is not None:
            mcap = float(mcap_info)
        elif shares is not None and yr_close is not None:
            mcap = float(shares) * float(yr_close)
        else:
            mcap = None
        tobins_q = None
        if assets and assets > 0 and mcap is not None:
            if book_eq is not None:
                tobins_q = (assets - book_eq + mcap) / assets
            elif debt is not None:
                tobins_q = (mcap + debt) / assets
        in_year = ret[ret.index.year == fy]
        rows.append({**base, "fiscal_year": fy, "period_end": ts.strftime("%Y-%m-%d"), "marketCap": mcap, "totalAssets": assets, "totalDebt": debt,
                     "bookEquity": book_eq, "netIncome": net_inc, "totalRevenue": rev, "capEx": abs(capex) if capex is not None else None,
                     "rndExpense": rnd, "roa": (net_inc / assets) if (net_inc is not None and assets) else None,
                     "leverage": (debt / assets) if (debt is not None and assets) else None,
                     "capex_intensity": (abs(capex) / assets) if (capex is not None and assets) else None,
                     "rnd_intensity": (rnd / assets) if (rnd is not None and assets) else None, "tobins_q": tobins_q,
                     "ann_equity_vol_5y": vol, "ann_equity_vol_yr": float(in_year.std() * (12 ** 0.5)) if len(in_year) >= 3 else vol, "status": "ok"})
    return rows


# ----------------------------------------------------------------------------- the source
def _is_rate_limit(exc: BaseException) -> bool:
    return "RateLimit" in type(exc).__name__ or "429" in str(exc) or "Too Many Requests" in str(exc)


def _safe(ticker: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", ticker)


@register_source
class YFinanceFinancials(_RateLimited):
    name = "yfinance_financials"
    provider = "Yahoo Finance annual statements and prices (via yfinance)"
    pillar = ("carbon_accounting", "climate")
    unit_key = "firm"
    frequency = "year"
    licence = "Yahoo terms; yfinance: Yahoo's API is for personal use"
    attribution = "Yahoo Finance (finance.yahoo.com)"
    redistribution = "fetch_only"
    tier = "scoped"
    outputs = ("yfinance_financials_panel.parquet",)
    min_interval = 1.5

    def _yf(self) -> Any:
        try:
            import yfinance as yf
        except ImportError as exc:
            raise SourceUnavailable(f"{self.name}: yfinance is not installed") from exc
        return yf

    def _grab(self, yf: Any, meta: dict) -> dict:
        tk = yf.Ticker(meta["ticker"])
        fi = tk.fast_info
        info = {}
        for key, field in (("shares", "shares"), ("marketCap", "marketCap"), ("currency", "currency")):
            try:
                v = fi.get(field)
                info[key] = None if v is None else (v if isinstance(v, str) else float(v))
            except Exception:  # noqa: BLE001 - fast_info fields are optional
                info[key] = None
        stmts = {"balance_sheet": tk.balance_sheet, "financials": tk.financials, "cashflow": tk.cashflow}
        hist = tk.history(period="5y", interval="1mo")
        close = hist["Close"] if hist is not None and "Close" in getattr(hist, "columns", []) else None
        return {"meta": meta, "fetched": date.today().isoformat(), "info": info, **{k: frame_to_dict(v) for k, v in stmts.items()}, "close": series_to_dict(close)}

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        uni = self.target_universe(home)
        if uni is None or uni.empty or "ticker" not in uni.columns:
            raise SourceUnavailable(f"{self.name}: pass --universe with a `ticker` column")
        yf = self._yf()
        raw = home.raw(self.name)
        raw.mkdir(parents=True, exist_ok=True)
        metas = []
        for _, r in uni.drop_duplicates("ticker").iterrows():
            tk = str(r["ticker"]).strip()
            if tk and tk.lower() != "nan":
                metas.append({"ticker": tk, **{c: (None if c not in uni.columns or pd.isna(r[c]) else str(r[c])) for c in META_COLUMNS},
                              "company_hint": (None if "company_hint" not in uni.columns or pd.isna(r.get("company_hint")) else str(r["company_hint"]))})
        written, errors = [], {}
        for meta in metas:
            dest = raw / f"{_safe(meta['ticker'])}.json.gz"
            if dest.exists() and not refresh:
                old = json.loads(gzip.decompress(dest.read_bytes()).decode("utf-8"))
                if old.get("balance_sheet") or old.get("financials") or old.get("cashflow"):
                    written.append(dest)
                    continue  # a ticker with statements is done; one without is asked for again
            self._throttle()
            try:
                record = self._grab(yf, meta)
            except Exception as exc:  # noqa: BLE001
                if _is_rate_limit(exc):
                    (raw / "state.json").write_text(json.dumps({"errors": errors}), encoding="utf-8")
                    raise SourceUnavailable(f"{self.name}: Yahoo rate limit reached after {len(written)} tickers; stopped, saved tickers kept; wait and re-run to resume") from None
                errors[meta["ticker"]] = type(exc).__name__
                continue
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(gzip.compress(json.dumps(record).encode("utf-8"), mtime=0))
            tmp.replace(dest)
            written.append(dest)
        (raw / "state.json").write_text(json.dumps({"errors": errors}), encoding="utf-8")
        if not written:
            raise SourceUnavailable(f"{self.name}: no ticker could be fetched ({len(errors)} errors)")
        return written

    def build(self, home: DataHome) -> list[Path]:
        raw = home.raw(self.name)
        rows: list[dict] = []
        for path in sorted(raw.glob("*.json.gz")):
            rows += financial_rows(json.loads(gzip.decompress(path.read_bytes()).decode("utf-8")))
        if not rows:
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({raw}); run with a universe first")
        panel = pd.DataFrame(rows, columns=ROW_COLUMNS)
        panel = panel.sort_values(["ticker", "fiscal_year"], ascending=[True, False]).reset_index(drop=True)
        return [write_table_file(panel, home.processed / self.outputs[0])]


__all__ = ["YFinanceFinancials", "financial_rows", "frame_to_dict", "dict_to_frame"]
