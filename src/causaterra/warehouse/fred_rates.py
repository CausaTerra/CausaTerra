"""
causaterra.warehouse.fred_rates
`us_treasury_10y` (`tier="bulk"`, `redistribution="open"`): the daily 10-year US Treasury constant-maturity yield, FRED
series DGS10 (Board of Governors of the Federal Reserve System, release H.15), averaged by calendar year as a decimal. It
is the risk-free rate input of `causaterra.packs.carbon_accounting.market_proxies.add_market_proxies`.

Terms (read 2026-12-16): the series' FRED page names the Board of Governors as source and carries no copyright note, and
the FRED API terms call a series copyrighted only when its notes say so. Those terms still apply to use of the API: a
personal key (`FRED_API_KEY`, free from fred.stlouisfed.org), the notice "This product uses the FRED(R) API but is not
endorsed or certified by the Federal Reserve Bank of St. Louis." on any application built on it, no obscuring of notices,
and no implied endorsement. Data are subject to revision; the series is quoted on an investment basis.

SP10 script 12 took the `^TNX` index through yfinance and filled any year it could not fetch from a hard-coded table. This
source has no fallback: a year with no observations is absent, and the current year is a partial average (`n_obs`,
`last_obs_date` say how far it runs). DGS10 and `^TNX` are close but not identical, so results differ from SP10 by the rate.

The key goes in the request URL, as the API requires; it is never written to disk or put in a message (errors name only
the HTTP status). One request per run; any HTTP or network error stops the run with nothing partial saved.
"""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse
from pathlib import Path

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source

API = "https://api.stlouisfed.org/fred/series/observations"
SERIES = "DGS10"
NOTICE = "This product uses the FRED(R) API but is not endorsed or certified by the Federal Reserve Bank of St. Louis."


def annual_rates(observations: list[dict]) -> pd.DataFrame:
    """Calendar-year mean of the daily yield in decimal (`rf_10y`), with `n_obs` and `last_obs_date`; "." (no value) is skipped."""
    df = pd.DataFrame(observations, columns=["date", "value"])
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["value"] = pd.to_numeric(df["value"], errors="coerce")  # FRED writes a missing day as "."
    df = df.dropna()
    if df.empty:
        return pd.DataFrame(columns=["year", "rf_10y", "n_obs", "last_obs_date"])
    df["year"] = df["date"].dt.year
    out = df.groupby("year").agg(rf_10y=("value", lambda s: float(s.mean()) / 100.0), n_obs=("value", "size"), last_obs_date=("date", "max")).reset_index()
    out["year"] = out["year"].astype(int)
    out["n_obs"] = out["n_obs"].astype(int)
    out["last_obs_date"] = out["last_obs_date"].dt.strftime("%Y-%m-%d")
    return out


@register_source
class USTreasury10Y(Source):
    name = "us_treasury_10y"
    provider = "FRED DGS10, Board of Governors of the Federal Reserve System (H.15), via the FRED API"
    pillar = ("general", "carbon_accounting")
    unit_key = "country"  # one US series; the annual rows are keyed by year
    frequency = "year"
    licence = "No copyright note on the DGS10 series page (read 2026-12-16); FRED API Terms of Use apply, including the required notice"
    attribution = ("Board of Governors of the Federal Reserve System (US), Market Yield on U.S. Treasury Securities at 10-Year Constant "
                   "Maturity, Quoted on an Investment Basis [DGS10], retrieved from FRED, Federal Reserve Bank of St. Louis. " + NOTICE)
    redistribution = "open"
    tier = "bulk"
    credentials = ("FRED_API_KEY",)
    outputs = ("us_treasury_10y_annual.parquet",)

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        key = self.require(home)["FRED_API_KEY"]
        url = f"{API}?{urllib.parse.urlencode({'series_id': SERIES, 'api_key': key, 'file_type': 'json'})}"
        try:
            body = http.get_bytes(url, timeout=120, headers={"Accept": "application/json"})
        except urllib.error.HTTPError as exc:
            hint = {400: "key or request not accepted; check FRED_API_KEY", 429: "rate limited", 403: "access denied"}.get(exc.code, "server error")
            raise SourceUnavailable(f"{self.name}: HTTP {exc.code} ({hint}); nothing saved; re-run later") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}); nothing saved; re-run later") from None
        try:
            if not isinstance(json.loads(body).get("observations"), list):
                raise ValueError
        except (ValueError, AttributeError):
            raise SourceUnavailable(f"{self.name}: unexpected response; nothing saved") from None
        dest = home.raw(self.name) / f"{SERIES}.json.gz"
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(gzip.compress(body, mtime=0))
        tmp.replace(dest)
        return [dest]

    def build(self, home: DataHome) -> list[Path]:
        src = home.raw(self.name) / f"{SERIES}.json.gz"
        if not src.exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({src.parent}); fetch first")
        obs = json.loads(gzip.decompress(src.read_bytes()))["observations"]
        return [write_table_file(annual_rates(obs), home.processed / self.outputs[0])]


__all__ = ["NOTICE", "USTreasury10Y", "annual_rates"]
