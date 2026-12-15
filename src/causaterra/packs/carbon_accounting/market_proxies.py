"""
causaterra.packs.carbon_accounting.market_proxies
Capital-market outcome proxies for a firm-year panel, from financial-statement and market columns plus an annual
risk-free rate. General finance formulas only; which firms count as shocked, and which years, is study configuration.

`add_market_proxies(panel, rf)` adds, per firm-year (`t`), and one-year-ahead leads (`*_t1`, only where year `t+1` exists):

* `Rf_t`: the annual risk-free rate (decimal) for the year, from `rf`; a year with no rate stays missing (no fallback).
* `CoE_EP_proxy`: net income / market cap - `Rf_t` (earnings-yield cost of equity, net of the risk-free rate).
* `CoE_Easton_t1`: sqrt((NI_{t+2} - NI_{t+1}) / market cap_t) - `Rf_t`, the Easton (2004) PEG cost of equity with
  realised net income standing in for forecasts; needs consecutive years and NI_{t+2} > NI_{t+1} > 0.
* `Merton_DD`, `Spread_edf_bps`: Bharath-Shumway (2008) naive distance to default and implied spread (bps), from market
  cap, debt, equity volatility and `Rf_t` (recovery 45%, debt volatility 5% + 25% of equity volatility).
* `Disp_roa_vol`: standard deviation of ROA over the last three years (at least two observed).
* `*_t1` leads of `CoE_EP_proxy`, `tobins_q` (`TobinsQ_t1`), the volatility column (`EqVol_t1`), `Merton_DD`,
  `Spread_edf_bps` and `Disp_roa_vol`.

Ported from SP10 script 12 with identical arithmetic (checked against its output, see the development record). The risk-free
rate is an input: the `us_treasury_10y` source provides the FRED DGS10 yield, whereas SP10 used the `^TNX` index and a
hard-coded fallback for missing years, so numbers differ from SP10 by the rate alone. Columns the panel lacks give missing
values for the proxies that need them.
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np
import pandas as pd
from scipy.stats import norm

LEADS: tuple[tuple[str, str], ...] = (
    ("CoE_EP_proxy", "CoE_EP_proxy_t1"),
    ("tobins_q", "TobinsQ_t1"),
    ("__vol__", "EqVol_t1"),
    ("Merton_DD", "Merton_DD_t1"),
    ("Spread_edf_bps", "Spread_edf_bps_t1"),
    ("Disp_roa_vol", "Disp_roa_vol_t1"),
)


def _col(df: pd.DataFrame, name: str) -> pd.Series:
    return df[name] if name in df.columns else pd.Series(np.nan, index=df.index)


def add_market_proxies(
    panel: pd.DataFrame, rf: Mapping[int, float] | pd.Series, *, unit_col: str = "ticker", time_col: str = "year",
) -> pd.DataFrame:
    """The panel (sorted by unit and year, one row per unit-year) with the market proxies and their t+1 leads added."""
    unit, year = unit_col, time_col
    fin = panel.sort_values([unit, year]).drop_duplicates([unit, year]).copy()
    rf_map = dict(rf.items()) if isinstance(rf, pd.Series) else dict(rf)
    fin["Rf_t"] = fin[year].map(rf_map)
    mcap, ni = _col(fin, "marketCap"), _col(fin, "netIncome")

    valid_ep = (mcap > 0) & ni.notna() & fin["Rf_t"].notna()
    fin["CoE_EP_proxy"] = np.nan
    fin.loc[valid_ep, "CoE_EP_proxy"] = ni[valid_ep] / mcap[valid_ep] - fin.loc[valid_ep, "Rf_t"]

    g = fin.groupby(unit)
    ni_t1, ni_t2 = g["netIncome"].shift(-1) if "netIncome" in fin else ni, g["netIncome"].shift(-2) if "netIncome" in fin else ni
    yr_t1, yr_t2 = g[year].shift(-1), g[year].shift(-2)
    valid_easton = (yr_t1 == fin[year] + 1) & (yr_t2 == fin[year] + 2) & (mcap > 0) & (ni_t2 > ni_t1) & (ni_t1 > 0)
    fin["CoE_Easton_t1"] = np.nan
    fin.loc[valid_easton, "CoE_Easton_t1"] = np.sqrt((ni_t2[valid_easton] - ni_t1[valid_easton]) / mcap[valid_easton]) - fin.loc[valid_easton, "Rf_t"]

    vol_col = "ann_equity_vol_yr" if "ann_equity_vol_yr" in fin.columns else "ann_equity_vol_5y"
    if "totalDebt" in fin.columns:
        debt = fin["totalDebt"].fillna(0)
    else:
        debt = _col(fin, "leverage").fillna(0) * _col(fin, "totalAssets").fillna(0)
    vol = _col(fin, vol_col)
    valid_bs = (mcap > 0) & (debt > 0) & (vol > 0) & fin["Rf_t"].notna()
    fin["Merton_DD"] = np.nan
    fin["Spread_edf_bps"] = np.nan
    if valid_bs.any():
        e, f = mcap[valid_bs], debt[valid_bs]
        sig_e = vol[valid_bs].clip(lower=0.01)
        r = fin.loc[valid_bs, "Rf_t"]
        sig_v = (e / (e + f)) * sig_e + (f / (e + f)) * (0.05 + 0.25 * sig_e)
        dd = (np.log((e + f) / f) + (r - 0.5 * sig_v**2)) / sig_v
        fin.loc[valid_bs, "Merton_DD"] = dd
        fin.loc[valid_bs, "Spread_edf_bps"] = np.clip(-np.log(np.clip(1.0 - 0.45 * norm.cdf(-dd), 1e-6, 1.0)) * 10000.0, 0.0, None)

    if "roa" in fin.columns:
        fin["Disp_roa_vol"] = fin.groupby(unit)["roa"].transform(lambda s: s.rolling(3, min_periods=2).std())
    else:
        fin["Disp_roa_vol"] = np.nan

    consec = fin.groupby(unit)[year].shift(-1) == fin[year] + 1
    for src, dst in LEADS:
        s = fin[vol_col] if src == "__vol__" and vol_col in fin.columns else (fin[src] if src in fin.columns else None)
        fin[dst] = np.where(consec, fin.groupby(unit)[s.name].shift(-1), np.nan) if s is not None else np.nan
    return fin


__all__ = ["add_market_proxies"]
