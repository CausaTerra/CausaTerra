"""
Build the "rich" golden panel used to lock the reference behaviour on code paths the
quickstart panel leaves unidentified.

The quickstart panel makes several regressors collinear with the fixed effects:
- ln_Assets is constant (compute_cmw recomputes it from a constant totalAssets);
- Assur_Big4 (i % 3) duplicates sector (i % 3), absorbed by industry-cohort-year FE;
- HighPhysCarbon_ex_ante (i % 2) is pinned by jurisdiction (i % 6), so leave-one-out
  drops all within-treated variation;
- Shock_t1 is a pure year dummy, absorbed by the time FE;
- with pre_window = 3, the -3-year placebo equals Treat (always absorbed).

This panel assigns those variables independently of sector, jurisdiction and year, uses
three treated cohorts plus never-treated and transitional jurisdictions, and is paired with
pre_window = 4 (config_reference_rich.yaml). The CSV is committed, so the golden test never
depends on the NumPy RNG stream; this script documents how it was made.

    .venv\\Scripts\\python tests\\golden\\make_panel_reference_rich.py
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parent / "panel_reference_rich.csv"

# jurisdiction -> (first binding year or None, first transitional year or None)
JURISDICTIONS = {
    "EU_DE": (2022, None),
    "EU_FR": (2024, None),
    "EU_NL": (2024, None),
    "UK": (2026, 2022),
    "SG": (2026, None),
    "AU": (None, 2025),
    "US": (None, None),
    "JP": (None, None),
}
SECTORS = ["Materials", "Energy", "Industrials", "Utilities"]
YEARS = range(2016, 2027)


def build(seed: int = 20261215, n_firms: int = 96) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    jur_names = list(JURISDICTIONS)
    rows = []
    for i in range(n_firms):
        jur = jur_names[i % len(jur_names)]
        binding, transitional = JURISDICTIONS[jur]
        sector = SECTORS[int(rng.integers(len(SECTORS)))]
        high_phys = int(rng.random() < 0.5)
        assur_reasonable = int(rng.random() < 0.25)
        assur_limited = int((not assur_reasonable) and rng.random() < 0.4)
        assur_eng = int(rng.random() < 0.2)
        assur_big4 = int(rng.random() < 0.5)
        upstream_hhi = float(rng.uniform(0.05, 0.4))
        firm_fe = rng.normal(0.0, 0.25)
        log_assets0 = rng.normal(14.0, 1.0)
        shock_year = int(rng.integers(2019, 2026))  # firm-specific controversy shock
        assets_prev = float(np.exp(log_assets0))

        for yr in YEARS:
            if binding is not None and yr >= binding:
                regime = 2
            elif transitional is not None and yr >= transitional:
                regime = 1
            else:
                regime = 0
            treat_post = int(regime == 2)

            assets = assets_prev * float(np.exp(rng.normal(0.04, 0.08)))
            z_iv = float(rng.normal(0.0, 1.0))
            cmw_signal = (
                firm_fe
                + 0.03 * (yr - 2016)
                + 0.10 * treat_post
                + 0.30 * treat_post * high_phys
                - 0.08 * treat_post * assur_reasonable
                + 0.15 * z_iv
                + rng.normal(0.0, 0.06)
            )
            s3_disc = float(rng.uniform(800.0, 1200.0)) if rng.random() > 0.12 else 0.0
            shock_t1 = int(yr >= shock_year)

            rows.append(
                {
                    "ticker": f"RCH{i:03d}",
                    "year": yr,
                    "jurisdiction": jur,
                    "sector": sector,
                    "Regime": regime,
                    "HighPhysCarbon_ex_ante": high_phys,
                    "S1_tco2e": round(float(500.0 + rng.uniform(0.0, 200.0)), 2),
                    "S3_disclosed_matched": round(s3_disc, 2),
                    "S3_physical_matched": round(float(max(s3_disc, 1000.0) * np.exp(cmw_signal)), 2),
                    "Assets_t_minus_1": round(assets_prev, 2),
                    "totalAssets": round(assets, 2),
                    "roa": round(float(rng.normal(0.05, 0.03)), 4),
                    "leverage": round(float(rng.uniform(0.1, 0.6)), 4),
                    "capex_intensity": round(float(rng.uniform(0.01, 0.1)), 4),
                    "tobins_q": round(float(rng.uniform(0.8, 2.5)), 4),
                    "SpendShare_base": round(float(np.clip(0.55 - 0.12 * treat_post + rng.normal(0, 0.08), 0.0, 1.0)), 4),
                    "CAR": round(float(np.clip(0.10 + 0.05 * treat_post + rng.normal(0, 0.03), 0.0, 1.0)), 4),
                    "Assur_Reasonable": assur_reasonable,
                    "Assur_Limited": assur_limited,
                    "Assur_Engineering": assur_eng,
                    "Assur_Big4": assur_big4,
                    "upstream_hhi": round(upstream_hhi, 4),
                    "Shock_t1": shock_t1,
                    "z_bartik_iv": round(z_iv, 4),
                    "CoE_EP_proxy_t1": round(float(0.08 + 0.015 * cmw_signal + 0.004 * shock_t1 + rng.normal(0, 0.01)), 4),
                    "TobinsQ_t1": round(float(1.5 - 0.05 * cmw_signal - 0.03 * shock_t1 + rng.normal(0, 0.08)), 4),
                    "EqVol_t1": round(float(0.25 + 0.02 * cmw_signal + 0.01 * shock_t1 + rng.normal(0, 0.02)), 4),
                }
            )
            assets_prev = assets
    return pd.DataFrame(rows)


if __name__ == "__main__":
    df = build()
    df.to_csv(OUT, index=False)
    print(f"Wrote {len(df)} rows, {df['ticker'].nunique()} firms to {OUT}")
