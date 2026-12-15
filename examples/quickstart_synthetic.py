"""
Self-contained 30-second quickstart (offline, synthetic data).

Demonstrates the CausaTerra framework without requiring any API keys:
1. Loads `examples/synthetic_config.yaml` via `StudySpec.from_yaml(...)`
2. Registers a custom `@ct.register_adapter("reviewer_mock_overlay")` plugin
3. Runs `ct.Study(spec).run(...)` on `examples/synthetic_panel.csv`
4. Exports the `carbon_accounting` preset tables, the event-study figure, `run_manifest.json`,
   and `replication_report.md`
5. Verifies all SHA-256 input/artifact hashes with `ct.RunManifest.verify(...)`

Run from the repository root:
    uv run python examples/quickstart_synthetic.py
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

import causaterra as ct

EXAMPLES_DIR = Path(__file__).resolve().parent
DEFAULT_PANEL = EXAMPLES_DIR / "synthetic_panel.csv"
DEFAULT_CONFIG = EXAMPLES_DIR / "synthetic_config.yaml"
DEFAULT_OUT = EXAMPLES_DIR / "outputs"


def generate_synthetic_panel(seed: int = 42, n_firms: int = 60) -> pd.DataFrame:
    """Generate a realistic staggered-cohort carbon accounting panel (no network/API needed)."""
    rng = np.random.default_rng(seed)
    jurisdictions = ["EU_DE", "EU_FR", "UK", "SG", "US", "JP"]
    sectors = ["Materials", "Energy", "Industrials"]
    rows = []

    for i in range(n_firms):
        ticker = f"SYN{i:03d}"
        jur = jurisdictions[i % len(jurisdictions)]
        sec = sectors[i % len(sectors)]
        high_phys = int(i % 2 == 0)
        cohort = 2024 if jur in ("EU_DE", "EU_FR") else (2026 if jur in ("UK", "SG") else None)
        firm_fe = rng.normal(0.0, 0.25)

        for yr in range(2020, 2027):
            if cohort is not None and yr >= cohort:
                regime = 2
            elif jur == "UK" and yr >= 2022:
                regime = 1  # transitional relief
            else:
                regime = 0

            treat_post = int(regime == 2)
            # True staggered treatment effect on log(S3_physical / S3_disclosed)
            cmw_signal = (
                firm_fe
                + 0.04 * (yr - 2020)
                + 0.12 * treat_post
                + 0.35 * treat_post * high_phys
                + rng.normal(0.0, 0.05)
            )
            z_iv = float(rng.normal(0.0, 1.0))
            shock_t1 = int(yr >= 2024)
            s3_disc = 1000.0 if rng.random() > 0.10 else 0.0

            rows.append(
                {
                    "ticker": ticker,
                    "year": yr,
                    "jurisdiction": jur,
                    "sector": sec,
                    "Regime": regime,
                    "HighPhysCarbon_ex_ante": high_phys,
                    "S1_tco2e": round(float(500.0 + rng.uniform(0.0, 200.0)), 2),
                    "S3_disclosed_matched": s3_disc,
                    "S3_physical_matched": round(float(1000.0 * np.exp(cmw_signal)), 2),
                    "Assets_t_minus_1": 1_000_000.0,
                    "totalAssets": 1_000_000.0,
                    "ln_Assets": round(float(np.log(1_000_000.0) + rng.normal(0.0, 0.2)), 4),
                    "roa": round(float(rng.normal(0.05, 0.02)), 4),
                    "leverage": round(float(rng.uniform(0.1, 0.6)), 4),
                    "capex_intensity": round(float(rng.uniform(0.01, 0.1)), 4),
                    "tobins_q": round(float(rng.uniform(0.8, 2.5)), 4),
                    "SpendShare_base": round(float(np.clip(0.55 - 0.15 * treat_post + rng.normal(0, 0.08), 0.0, 1.0)), 4),
                    "CAR": round(float(np.clip(0.10 + 0.05 * treat_post + rng.normal(0, 0.03), 0.0, 1.0)), 4),
                    "Assur_Reasonable": int(i % 4 == 0),
                    "Assur_Limited": int(i % 4 == 1),
                    "Assur_Engineering": int(i % 5 == 0),
                    "Assur_Big4": int(i % 3 == 0),
                    "upstream_hhi": round(float(rng.uniform(0.05, 0.4)), 4),
                    "Shock_t1": shock_t1,
                    "z_bartik_iv": round(z_iv, 4),
                    "CoE_EP_proxy_t1": round(float(0.08 + 0.015 * cmw_signal + 0.01 * z_iv + rng.normal(0, 0.01)), 4),
                    "TobinsQ_t1": round(float(1.5 - 0.05 * cmw_signal + rng.normal(0, 0.08)), 4),
                    "EqVol_t1": round(float(0.25 + 0.02 * cmw_signal + rng.normal(0, 0.02)), 4),
                }
            )
    return pd.DataFrame(rows)


def main(
    *,
    panel_path: Path = DEFAULT_PANEL,
    config_path: Path = DEFAULT_CONFIG,
    out_dir: Path = DEFAULT_OUT,
    reps: int | None = None,
) -> dict:
    """Run the self-contained synthetic quickstart and return the verification report."""
    if not panel_path.exists():
        panel_path.parent.mkdir(parents=True, exist_ok=True)
        generate_synthetic_panel().to_csv(panel_path, index=False)

    # 1. Load & validate declarative StudySpec
    spec = ct.StudySpec.from_yaml(config_path)
    if reps is not None:
        spec.reps = reps
        spec.validate()

    # 2. Demonstrate custom plugin adapter registration (no API keys required)
    @ct.register_adapter("reviewer_mock_overlay")
    class ReviewerMockOverlay(ct.BaseDataAdapter):
        def fetch(self, **kwargs):
            return pd.DataFrame(
                {
                    "ticker": ["SYN000", "SYN001"],
                    "year": [2024, 2024],
                    "reviewer_flag": [1, 1],
                }
            )

    spec.adapters = ["reviewer_mock_overlay"]

    # 3. Execute full cohort-stacked DiD pipeline
    results = ct.Study(spec).run(panel_path=panel_path)
    att = results.manifest.attrition
    print(f"[Quickstart] Raw rows={att['raw_rows']} ({att['raw_firms']} firms) -> Stacked rows={att['stacked_rows']}")
    print(f"[Quickstart] Cohorts={att['stacked_cohorts']} | Tables generated={len(results.tables)}")

    if "stacked_did" in results.tables:
        t3 = results.tables["stacked_did"]
        cmw = t3[t3["outcome"] == "CMW"].set_index("term")
        for term, label in [("Treat_x_Post", "DiD"), ("Treat_x_Post_x_HighPhys", "triple-difference")]:
            if term in cmw.index:  # a term collinear with the others is dropped, not reported
                row = cmw.loc[term]
                print(
                    f"[Quickstart] CMW {label} coef={row['coef']:.4f}, "
                    f"se={row['se_twoway']:.4f}, p_wild_webb={row['p_wild_webb']:.4f}"
                )

    # 4. Export tables, figure, run_manifest.json, and replication_report.md
    exported_dir = results.export(out_dir, include_report=True)
    print(f"[Quickstart] Exported bundle & replication_report.md to: {exported_dir}")

    # 5. Verify manifest integrity
    ver = ct.RunManifest.verify(exported_dir / "run_manifest.json")
    print(f"[Quickstart] Manifest verify: ok={ver['ok']} ({ver['checked_files']} files checked)")
    if not ver["ok"]:
        raise RuntimeError(f"Quickstart manifest verification failed: {ver['errors']}")
    return ver


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run CausaTerra synthetic quickstart (no API keys).")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT, help="Output directory.")
    parser.add_argument("--reps", type=int, default=None, help="Override bootstrap replications.")
    args = parser.parse_args()
    main(out_dir=args.out_dir, reps=args.reps)
