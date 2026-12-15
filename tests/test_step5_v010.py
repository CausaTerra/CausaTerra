"""
Step 5 (v0.1.0) unit and integration tests:
1. DataHome Parquet multi-entity spine & leading-zero string ID preservation
2. core/keys.py interval-dated EntityCrosswalk (M&A point-in-time vs as_of_fallback) & ratio-safe rollups
3. Exact provenance tracking (fixing processed/ glob over-recording), 3-tier licence verdict & --public-deposit
4. Migrated free warehouse sources & Tier A (bulk) vs Tier B (scoped --universe) ingestion rules
5. StudySpec v2, pluggable design (`none`, `continuous_dose`, `on_off`), non-causal cross-sectional runs,
   and Metric.measurement_basis common-driver lineage detection.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import causaterra as ct
from causaterra.cli import extract_cli, ingest_cli
from causaterra.core.keys import normalize_time_key
from causaterra.warehouse import DataHome, get_source, ingest, list_sources


# ---------------------------------------------------------------------------
# 1. Parquet Multi-Entity Spine & String Identifier Preservation
# ---------------------------------------------------------------------------


def test_parquet_entity_spine_preserves_leading_zeros_and_feeds_eu_osf(tmp_path):
    home = DataHome(tmp_path / "home")
    firms = pd.DataFrame(
        {
            "firm_id": ["F001", "F002"],
            "ticker": ["AIR.PA", "AAPL"],
            "company_hint": ["Airbus SE", "Apple Inc"],
            "lei": ["96950023SCR9X9F3L662", "HWUPKR0MPOU8FGXBT394"],
            "isin": ["NL0000235190", "US0378331005"],
            "cik": ["0000999999", "0000320193"],
            "company_number": ["00041424", "00123450"],
            "country_iso3": ["FRA", "USA"],
            "nace": ["0111", "0262"],
            "naics": ["003364", "003341"],
            "sector": ["Manufacturing", "Technology"],
            "is_active_spine": [True, True],
        }
    )
    home.write_entity("firms", firms)
    assert home.entity_path("firms").exists()

    loaded = home.read_entity("firms")
    assert loaded["cik"].tolist() == ["0000999999", "0000320193"]
    assert loaded["company_number"].tolist() == ["00041424", "00123450"]
    assert loaded["nace"].tolist() == ["0111", "0262"]
    assert loaded["naics"].tolist() == ["003364", "003341"]

    # EUOSF crosswalk reads entities/firms.parquet via ISIN + country_iso3 without cohort_role
    raw_osf = home.raw("eu_osf")
    pd.DataFrame(
        {
            "firm": ["OSF_1"],
            "isin": ["NL0000235190"],
            "name": ["Unrelated Spelling NV"],
            "country": ["FR"],
            "primary_sics_sector": ["Aerospace"],
        }
    ).to_csv(raw_osf / "osf_companies.csv", index=False)

    eu_src = get_source("eu_osf")
    cw = eu_src.crosswalk(home)
    assert len(cw) == 1
    assert cw.iloc[0]["osf_firm_id"] == "OSF_1"
    assert "cohort_role" not in cw.columns


# ---------------------------------------------------------------------------
# 2. core/keys.py: Interval-Dated Crosswalk & Ratio-Safe Cross-Pillar Rollups
# ---------------------------------------------------------------------------


def test_interval_dated_crosswalk_prevents_ma_lookahead_and_tracks_fallbacks():
    links = pd.DataFrame(
        [
            # FAC_01 owned by FIRM_A in 2018-2020, divested to FIRM_B in 2021-2025
            {
                "child_type": "facility",
                "child_id": "0010",
                "parent_type": "firm",
                "parent_id": "FIRM_A",
                "valid_from": 2018,
                "valid_to": 2020,
                "ownership_weight": 1.0,
                "as_of_fallback": False,
            },
            {
                "child_type": "facility",
                "child_id": "0010",
                "parent_type": "firm",
                "parent_id": "FIRM_B",
                "valid_from": 2021,
                "valid_to": 2025,
                "ownership_weight": 1.0,
                "as_of_fallback": False,
            },
            # FAC_02 has only an undated static snapshot link -> flagged as as_of_fallback
            {
                "child_type": "facility",
                "child_id": "0020",
                "parent_type": "firm",
                "parent_id": "FIRM_B",
                "valid_from": np.nan,
                "valid_to": np.nan,
                "ownership_weight": 0.5,
            },
        ]
    )
    cw = ct.EntityCrosswalk(links)

    fac_obs = pd.DataFrame(
        {
            "facility_id": ["0010", "0010", "0020"],
            "year": [2019, 2022, 2019],
            "ghg_tco2e": [100.0, 120.0, 80.0],
        }
    )

    resolved, diag = cw.resolve(fac_obs, child_col="facility_id", child_type="facility", time_col="year")
    assert resolved["firm_id"].tolist() == ["FIRM_A", "FIRM_B", "FIRM_B"]
    assert diag["matched_rows"] == 3
    assert diag["as_of_fallback_rows"] == 1

    # Strict mode forbids undated snapshot links to block M&A look-ahead bias
    strict_res, strict_diag = cw.resolve(
        fac_obs,
        child_col="facility_id",
        child_type="facility",
        time_col="year",
        allow_as_of_fallback=False,
    )
    assert strict_res["firm_id"].isna().tolist() == [False, False, True]
    assert strict_diag["matched_rows"] == 2
    assert strict_diag["unmatched_rows"] == 1
    assert strict_diag["as_of_fallback_rows"] == 0


def test_ratio_safe_mixed_frequency_cross_pillar_rollups_and_min_coverage():
    # Rejects naive unweighted 'mean' of ratios
    with pytest.raises(ValueError, match="unweighted 'mean' of ratios is prohibited"):
        ct.RollupRule(out_col="bad_sci", agg="mean", value_col="daily_sci")

    # Service-day GreenOps telemetry: Day 1 has low traffic (10 reqs) & dirty grid (100 g -> ratio 10.0);
    # Days 2-5 have high traffic (1000 reqs/day) & clean grid (1000 g/day -> ratio 1.0).
    # Naive mean of daily ratios = (10 + 1 + 1 + 1 + 1)/5 = 2.80 (wrong!).
    # True annual SCI = sum(carbon_g) / sum(requests) = 4100 / 4010 = 1.02244...
    daily = pd.DataFrame(
        {
            "firm_id": ["F1"] * 5 + ["F2"] * 2,
            "timestamp": [
                "2024-01-01",
                "2024-03-01",
                "2024-06-01",
                "2024-09-01",
                "2024-12-01",
                "2024-01-01",
                "2024-02-01",
            ],
            "carbon_g": [100.0, 1000.0, 1000.0, 1000.0, 1000.0, 50.0, 50.0],
            "requests": [10.0, 1000.0, 1000.0, 1000.0, 1000.0, 50.0, 50.0],
        }
    )
    daily["year"] = normalize_time_key(daily["timestamp"], "year")

    rolled, diag = ct.rollup_panel(
        daily,
        group_cols=["firm_id", "year"],
        rules=[
            ct.RollupRule(
                out_col="annual_sci",
                agg="ratio_of_sums",
                numerator_col="carbon_g",
                denominator_col="requests",
                min_coverage=0.80,
                expected_count=5,
            ),
            ct.RollupRule(
                out_col="total_carbon_g",
                agg="sum",
                value_col="carbon_g",
                min_coverage=0.80,
                expected_count=5,
            ),
        ],
    )
    rolled = rolled.set_index("firm_id")
    assert rolled.loc["F1", "annual_sci"] == pytest.approx(4100.0 / 4010.0)
    assert rolled.loc["F1", "total_carbon_g"] == pytest.approx(4100.0)
    # F2 only has 2/5 days (40% < 80% min_coverage) -> NaN + tallied in diagnostics
    assert np.isnan(rolled.loc["F2", "annual_sci"])
    assert diag["below_min_coverage"]["annual_sci"] == 1


# ---------------------------------------------------------------------------
# 3. Exact Extract Provenance, 3-Tier Licence Verdict & --public-deposit
# ---------------------------------------------------------------------------


def _seed_minimal_home(home: DataHome) -> None:
    proc = home.processed
    pd.DataFrame(
        {
            "ticker": ["A", "A", "B", "B"],
            "fiscal_year": [2018, 2019, 2018, 2019],
            "totalAssets": [100.0, 110.0, 80.0, 90.0],
            "totalRevenue": [50.0, 55.0, 40.0, 45.0],
            "roa": [0.05, 0.06, 0.04, 0.05],
            "leverage": [0.3, 0.3, 0.2, 0.2],
            "capex_intensity": [0.04, 0.04, 0.03, 0.03],
            "rnd_intensity": [0.01, 0.01, 0.01, 0.01],
            "tobins_q": [1.2, 1.3, 1.1, 1.2],
            "ann_equity_vol_5y": [0.2, 0.2, 0.2, 0.2],
        }
    ).to_parquet(proc / "free_firm_financials_panel.parquet", index=False)
    pd.DataFrame(
        {
            "ticker": ["A", "A", "B", "B"],
            "reporting_year": [2018, 2019, 2018, 2019],
            "filing_year": [2019, 2020, 2019, 2020],
            "total_s1_emissions_ghg": [10.0, 12.0, 8.0, 9.0],
            "total_s2_lb_emissions_ghg": [5.0, 5.0, 4.0, 4.0],
            "total_s3_emissions_ghg": [100.0, 110.0, 80.0, 85.0],
            "SpendShare_base": [0.4, 0.3, 0.5, 0.5],
            "assur_level": ["limited"] * 4,
            "assur_provider": ["KPMG"] * 4,
        }
    ).to_parquet(proc / "nzdpu_firm_year_panel.parquet", index=False)
    pd.DataFrame(
        {
            "ticker": ["A", "A", "B", "B"],
            "reporting_year": [2018, 2019, 2018, 2019],
            "cat_num": [1, 1, 1, 1],
            "emissions_ghg": [50.0, 55.0, 40.0, 42.0],
        }
    ).to_parquet(proc / "nzdpu_scope3_categories.parquet", index=False)
    pd.DataFrame(
        {
            "ticker": ["A", "B"],
            "year": [2019, 2019],
            "scope1_tco2e": [12.0, 9.0],
            "scope2_loc_tco2e": [5.0, 4.0],
            "energy_total_mwh": [40.0, 30.0],
            "gov_climate_remun_pct": [10.0, 0.0],
            "scope1_tco2e_scale_flag": [0, 0],
        }
    ).to_parquet(proc / "eu_osf_esg_panel_clean.parquet", index=False)


def test_extract_ignores_unconsumed_processed_files_and_splits_public_deposit(tmp_path):
    home = DataHome(tmp_path / "home")
    _seed_minimal_home(home)

    # Plant an UNUSED fetch_only file in processed/ to verify extract.py no longer globs everything
    pd.DataFrame({"ticker": ["A"], "year": [2019], "Disp_eps_surprise_t1": [0.12]}).to_parquet(
        home.processed / "yfinance_earnings_history.parquet", index=False
    )

    study = tmp_path / "study"
    (study / "data").mkdir(parents=True)
    pd.DataFrame(
        {
            "ticker": ["A", "B"],
            "company_hint": ["Alpha", "Beta"],
            "jurisdiction": ["EU", "US"],
            "sector": ["Materials", "Retail"],
            "cohort_role": ["Treated (2019)", "Control"],
        }
    ).to_csv(study / "data" / "universe.csv", index=False)
    (study / "data" / "rules.csv").write_text(
        "jurisdiction,cohort_contains,start,end,regime\nEU,2019,2019,,2\n", encoding="utf-8"
    )

    # 1. Pure open run: unused yfinance file in processed/ must NOT taint provenance or verdict
    (study / "study_open.yaml").write_text(
        "extract:\n"
        "  universe: data/universe.csv\n"
        "  regime_rules: data/rules.csv\n"
        "  ex_ante_base_years: [2018]\n"
        "  columns: [ticker, year, Regime, S1_tco2e]\n"
        "  out: data/panel_open.parquet\n",
        encoding="utf-8",
    )
    assert extract_cli(["--config", str(study / "study_open.yaml"), "--home", str(home.root)]) == 0
    prov_open = json.loads((study / "data" / "panel_open.parquet.provenance.json").read_text(encoding="utf-8"))
    assert "yfinance_earnings_history.parquet" not in prov_open["processed_files"]
    assert prov_open["deposit_verdict"]["verdict"] == "PUBLIC_REDISTRIBUTION_OK"
    assert prov_open["deposit_verdict"]["can_publish_full_panel"] is True

    # 2. Overlay a fetch_only source (`yfinance_earnings_history.parquet`) and run --public-deposit
    (study / "study_restricted.yaml").write_text(
        "extract:\n"
        "  universe: data/universe.csv\n"
        "  regime_rules: data/rules.csv\n"
        "  ex_ante_base_years: [2018]\n"
        "  overlays:\n"
        "    - {file: yfinance_earnings_history.parquet}\n"
        "  columns: [ticker, year, Regime, S1_tco2e, Disp_eps_surprise_t1]\n"
        "  out: data/panel.csv\n"
        "panel: data/panel.csv\n"
        "out_dir: outputs\n"
        "reps: 0\n"
        "export_formats: [csv]\n"
        "analyses:\n"
        "  - {name: descriptives, columns: [S1_tco2e, Disp_eps_surprise_t1]}\n",
        encoding="utf-8",
    )
    assert (
        extract_cli(
            [
                "--config",
                str(study / "study_restricted.yaml"),
                "--home",
                str(home.root),
                "--public-deposit",
            ]
        )
        == 0
    )

    pub_csv = study / "data" / "panel_public.csv"
    dep_json = study / "data" / "panel.csv.public_deposit.json"
    assert pub_csv.exists() and dep_json.exists()

    pub_df = pd.read_csv(pub_csv)
    assert "Disp_eps_surprise_t1" not in pub_df.columns
    assert list(pub_df.columns) == ["ticker", "year", "Regime", "S1_tco2e"]

    # Round-trip verification succeeds on both public panel and reconstructed full panel
    ver_ok = ct.verify_public_deposit(
        dep_json,
        public_panel_path=pub_csv,
        reconstructed_panel_path=study / "data" / "panel.csv",
    )
    assert ver_ok["ok"], ver_ok["errors"]

    # Tampering with reconstructed restricted column fails verification
    bad_rec = tmp_path / "tampered_panel.csv"
    tampered = pd.read_csv(study / "data" / "panel.csv")
    tampered.loc[0, "Disp_eps_surprise_t1"] = 999.0
    tampered.to_csv(bad_rec, index=False)
    ver_bad = ct.verify_public_deposit(dep_json, reconstructed_panel_path=bad_rec)
    assert not ver_bad["ok"]
    assert any("Disp_eps_surprise_t1" in e for e in ver_bad["errors"])

    # Study.run() automatically inherits provenance verdict into RunManifest & replication_report.md
    spec = ct.StudySpec.from_yaml(study / "study_restricted.yaml")
    p_path, out_dir = spec.resolve_paths(study)
    res = ct.Study(spec).run(panel_path=p_path)
    assert res.manifest.deposit_verdict["verdict"] == "RESTRICTED_COLUMNS_PRESENT"
    assert "Disp_eps_surprise_t1" in res.manifest.deposit_verdict["restricted_columns"]
    res.export(out_dir, include_report=True)
    rep_md = (out_dir / "replication_report.md").read_text(encoding="utf-8")
    assert "## 5. Data Licences & Zenodo Deposit Checklist" in rep_md
    assert "`Disp_eps_surprise_t1`" in rep_md


# ---------------------------------------------------------------------------
# 4. Migrated Free Warehouse Sources & Tier A (Bulk) vs Tier B (Scoped) Rules
# ---------------------------------------------------------------------------


def test_migrated_free_sources_and_scoped_tier_enforcement(tmp_path):
    registered = set(list_sources())
    for name in (
        "sbti_targets",
        "fred_synthetic_oas",
        "public_enforcement",
        "gdelt_controversy",
        "yfinance_earnings_history",
    ):
        assert name in registered
        meta = get_source(name).meta
        assert meta.redistribution in ("open", "fetch_only")

    home = DataHome(tmp_path / "home")
    # Requesting a Tier B (`scoped`) source online without --universe reports a clear message
    st = ingest(home, ["yfinance_earnings_history"], fetch=True, universe=None)
    assert st["yfinance_earnings_history"].startswith("unavailable")
    assert "--universe" in st["yfinance_earnings_history"]
    assert ingest_cli(["--home", str(home.root), "--sources", "yfinance_earnings_history"]) == 1

    # Offline build (`--offline` / `fetch=False`) from cached raw data succeeds cleanly into Parquet
    raw_yf = home.raw("yfinance_earnings_history")
    pd.DataFrame(
        {
            "ticker": ["AAA", "AAA"],
            "quarter": ["2024-03-31", "2024-06-30"],
            "epsActual": [1.20, 0.90],
            "epsEstimate": [1.00, 1.00],
        }
    ).to_csv(raw_yf / "earnings_history.csv", index=False)
    assert ingest_cli(["--home", str(home.root), "--sources", "yfinance_earnings_history", "--offline"]) == 0
    built = pd.read_parquet(home.processed / "yfinance_earnings_history.parquet")
    assert list(built["ticker"]) == ["AAA"]
    assert built["Disp_eps_surprise_t1"].iloc[0] > 0


# ---------------------------------------------------------------------------
# 5. StudySpec v2, Non-Causal / Continuous Designs & Metric Lineage Guardrail
# ---------------------------------------------------------------------------


def test_non_causal_cross_sectional_lcsa_and_continuous_dose_studies_run_cleanly(tmp_path):
    # A. Cross-sectional LCSA study: NO time/year, NO sector, NO jurisdiction, NO Regime
    lcsa_df = pd.DataFrame(
        {
            "product_id": [f"P{i:02d}" for i in range(12)],
            "product_group": ["Steel", "Cement", "Plastics"] * 4,
            "gwp100_kg": np.linspace(10.0, 120.0, 12),
            "lcc_eur": np.linspace(50.0, 200.0, 12),
        }
    )
    spec_lcsa = ct.StudySpec.from_dict(
        {
            "study": {"name": "product_lcsa_demo", "seed": 7},
            "panel": {"unit": {"col": "product_id"}, "time": None},
            "design": {"type": "none"},
            "analyses": [
                {"name": "descriptives", "columns": ["gwp100_kg", "lcc_eur"]},
                {"name": "coverage", "by": "product_group"},
            ],
            "outputs": {"dir": str(tmp_path / "lcsa_out"), "formats": ["csv", "md"]},
        }
    )
    res_lcsa = ct.Study(spec_lcsa).run(panel=lcsa_df)
    assert res_lcsa.stacked_panel.empty
    assert res_lcsa.manifest.attrition["design_type"] == "none"
    assert res_lcsa.manifest.attrition["raw_firms"] == 12
    assert set(res_lcsa.tables) == {"descriptives", "coverage"}
    assert "binding_obs" not in res_lcsa.tables["coverage"].columns

    # B. Continuous-dose climate study: facility-year + CBAM dose, NO sector and NO integer Regime
    clim_df = pd.DataFrame(
        {
            "facility_id": [f"FAC{i:02d}" for i in range(10) for _ in (2022, 2023)],
            "year": [2022, 2023] * 10,
            "country": (["DEU", "DEU", "POL", "POL", "FRA", "FRA", "ESP", "ESP", "ITA", "ITA"]) * 2,
            "cbam_dose": np.linspace(0.0, 1.5, 20),
            "plant_ghg": np.linspace(100.0, 500.0, 20),
        }
    )
    spec_clim = ct.StudySpec.from_dict(
        {
            "panel": {"unit": "facility_id", "time": "year", "cluster": {"primary": "country"}},
            "design": {"type": "continuous_dose", "dose_col": "cbam_dose"},
            "analyses": [
                {"name": "descriptives", "columns": ["cbam_dose", "plant_ghg"]},
                {"name": "coverage", "by": "country"},
            ],
            "reps": 0,
            "export_formats": ["csv"],
        }
    )
    res_clim = ct.Study(spec_clim).run(panel=clim_df)
    assert res_clim.manifest.attrition["design_type"] == "continuous_dose"
    assert res_clim.stacked_panel.empty
    assert set(res_clim.tables) == {"descriptives", "coverage"}


def test_metric_measurement_basis_detects_shared_spend_driver():
    @ct.register_metric(
        "test_eeio_elca",
        pillar="lcsa",
        requires=("test_proc_spend_usd", "test_eeio_factor"),
        produces=("Test_EEIO_GWP",),
        direction=-1,
        measurement_basis="spend_scaled",
    )
    def _eeio_elca(df: pd.DataFrame) -> pd.DataFrame:
        return df.assign(Test_EEIO_GWP=df["test_proc_spend_usd"] * df["test_eeio_factor"])

    @ct.register_metric(
        "test_eeio_slca",
        pillar="lcsa",
        requires=("test_proc_spend_usd", "test_ilo_risk"),
        produces=("Test_SLCA_Risk",),
        direction=-1,
        measurement_basis="spend_scaled",
    )
    def _eeio_slca(df: pd.DataFrame) -> pd.DataFrame:
        return df.assign(Test_SLCA_Risk=df["test_proc_spend_usd"] * df["test_ilo_risk"])

    @ct.register_metric(
        "test_phys_elca",
        pillar="lcsa",
        requires=("test_plant_mwh", "test_grid_ef"),
        produces=("Test_Phys_GWP",),
        direction=-1,
        measurement_basis="physical",
    )
    def _phys_elca(df: pd.DataFrame) -> pd.DataFrame:
        return df.assign(Test_Phys_GWP=df["test_plant_mwh"] * df["test_grid_ef"])

    # Two spend-scaled pillars sharing `test_proc_spend_usd` -> automatic common-driver warning
    spurious = ct.shared_input_lineage(["Test_EEIO_GWP", "Test_SLCA_Risk"])
    assert spurious["shared_driver_warning"] is True
    assert "test_proc_spend_usd" in spurious["shared_inputs"]

    # Physical E-LCA + spend-scaled S-LCA share no spend input -> no warning
    clean = ct.shared_input_lineage(["Test_Phys_GWP", "Test_SLCA_Risk"])
    assert clean["shared_driver_warning"] is False
    assert clean["shared_inputs"] == {}
