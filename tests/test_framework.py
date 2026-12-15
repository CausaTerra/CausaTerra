"""Unit and integration tests for the CausaTerra framework API."""

from __future__ import annotations

from pathlib import Path
import numpy as np
import pandas as pd
import pytest

import causaterra as ct
from causaterra.cli import verify_manifest_cli


CONTROLS = ["ln_Assets", "roa", "leverage", "capex_intensity", "tobins_q"]


def _carbon_spec(**kw) -> ct.StudySpec:
    """The carbon_accounting preset with the standard controls."""
    kw.setdefault("controls", CONTROLS)
    return ct.StudySpec(preset="carbon_accounting", **kw)


def _make_framework_panel(seed: int = 2026) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    jurisdictions = [f"J{j}" for j in range(6)]
    sectors = ["Mat", "Eng", "Fin"]
    rows = []
    for i in range(60):
        tk = f"F{i:03d}"
        jur = jurisdictions[i % 6]
        sec = sectors[i % 3]
        high_phys = int(i % 2 == 0)
        cohort = 2024 if jur in ("J0", "J1") else (2026 if jur in ("J2", "J3") else None)
        firm_fe = rng.normal(0.0, 0.3)
        for yr in range(2020, 2027):
            regime = 2 if (cohort is not None and yr >= cohort) else 0
            treat_post = int(regime == 2)
            y = firm_fe + 0.04 * (yr - 2020) + 0.12 * treat_post + 0.35 * treat_post * high_phys + rng.normal(0, 0.05)
            rows.append(
                {
                    "ticker": tk,
                    "year": yr,
                    "jurisdiction": jur,
                    "sector": sec,
                    "Regime": regime,
                    "HighPhysCarbon_ex_ante": high_phys,
                    "S1_tco2e": 500.0 + rng.uniform(0, 200),
                    "S3_disclosed_matched": 1000.0 if rng.random() > 0.1 else 0.0,
                    "S3_physical_matched": 1000.0 * np.exp(y),
                    "Assets_t_minus_1": 1e6,
                    "totalAssets": 1e6,
                    "ln_Assets": float(np.log(1e6) + rng.normal(0, 0.2)),
                    "roa": float(rng.normal(0.05, 0.02)),
                    "leverage": float(rng.uniform(0.1, 0.6)),
                    "capex_intensity": float(rng.uniform(0.01, 0.1)),
                    "tobins_q": float(rng.uniform(0.8, 2.5)),
                    "SpendShare_base": float(rng.uniform(0.1, 0.9)),
                    "CAR": float(rng.uniform(0.0, 0.3)),
                    "Assur_Reasonable": int(i % 4 == 0),
                    "Assur_Limited": int(i % 4 == 1),
                    "Assur_Engineering": int(i % 5 == 0),
                    "Assur_Big4": int(i % 3 == 0),
                    "upstream_hhi": float(rng.uniform(0.05, 0.4)),
                    "Shock_t1": int(yr >= 2024),
                    "CoE_EP_proxy_t1": float(0.08 + 0.01 * treat_post + rng.normal(0, 0.01)),
                    "TobinsQ_t1": float(1.5 + 0.1 * treat_post + rng.normal(0, 0.1)),
                    "EqVol_t1": float(0.25 + 0.02 * treat_post + rng.normal(0, 0.03)),
                }
            )
    return pd.DataFrame(rows)


def test_public_exports():
    expected_lowlevel = [
        "econometrics",
        "adapters",
        "cli",
        "validate_panel_schema",
        "build_stacked_panel",
        "compute_cmw",
        "fit_twoway_fe_ols",
        "fit_twoway_fe_iv",
        "entropy_balance_weights",
        "compute_smd_balance",
        "propensity_score_match",
        "fit_heckman_selection",
        "plot_event_study",
        "webb_six_point_weights",
        "winsorize_series",
    ]
    for sym in expected_lowlevel:
        assert hasattr(ct, sym), f"Missing low-level export: {sym}"
        assert sym in ct.__all__

    expected_framework = [
        "Study",
        "StudySpec",
        "StudyResult",
        "RunManifest",
        "BaseDataAdapter",
        "register_adapter",
        "get_adapter",
        "list_adapters",
        "ReportBundle",
    ]
    for sym in expected_framework:
        assert hasattr(ct, sym), f"Missing framework export: {sym}"
        assert sym in ct.__all__


def test_studyspec_from_yaml_and_validation():
    cfg_path = Path(__file__).resolve().parent / "fixtures" / "nested_config.yaml"
    spec = ct.StudySpec.from_yaml(cfg_path)
    assert spec.unit_col == "ticker"
    assert spec.time_col == "year"
    assert spec.pre_window == 3
    assert spec.post_window == 2
    assert spec.reps == 999
    assert spec.export_formats == ["csv", "md", "tex"]
    assert spec.controls == ["ln_Assets", "roa"]
    assert spec.analyses == [{"name": "did", "outcomes": ["y"]}]

    with pytest.raises(ValueError, match="pre_window"):
        ct.StudySpec(pre_window=0)
    with pytest.raises(ValueError, match="export_formats"):
        ct.StudySpec(export_formats=["xlsx"])


def test_study_end_to_end_run_export_and_verify(tmp_path):
    panel = _make_framework_panel()
    panel_csv = tmp_path / "synthetic_panel.csv"
    panel.to_csv(panel_csv, index=False)

    spec = _carbon_spec(
        panel_path=str(panel_csv),
        out_dir=str(tmp_path / "out"),
        reps=49,
        seed=42,
        export_formats=["csv", "md", "tex"],
    )
    results = ct.Study(spec).run(panel_path=panel_csv)

    assert isinstance(results, ct.StudyResult)
    assert "descriptive_stats" in results.tables
    assert "stacked_did" in results.tables
    assert "heckman" in results.tables
    assert [t["name"] for t in results.manifest.tables] == list(results.tables)
    assert results.manifest.attrition["raw_rows"] == len(panel)
    assert results.manifest.attrition["stacked_rows"] > 0

    out_dir = results.export(tmp_path / "out", include_report=True)
    manifest_path = out_dir / "run_manifest.json"
    report_path = out_dir / "replication_report.md"
    assert manifest_path.exists()
    assert report_path.exists()
    report_text = report_path.read_text(encoding="utf-8")
    assert "# `CausaTerra` Replication Report" in report_text
    assert "### `stacked_did` (did)" in report_text

    # Verify manifest passes cleanly
    ver = ct.RunManifest.verify(manifest_path)
    assert ver["ok"], f"Manifest verification failed: {ver['errors']}"
    assert verify_manifest_cli(["--manifest", str(manifest_path)]) == 0

    # Tamper with input CSV and confirm SHA-256 check catches it
    panel_csv.write_text(panel_csv.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    ver_bad = ct.RunManifest.verify(manifest_path)
    assert not ver_bad["ok"]
    assert any("Input SHA-256 mismatch" in e for e in ver_bad["errors"])
    assert verify_manifest_cli(["--manifest", str(manifest_path)]) == 1


def test_custom_adapter_registration_and_builtin_adapters():
    @ct.register_adapter("mock_source")
    class MockSourceAdapter(ct.BaseDataAdapter):
        def fetch(self, **kwargs):
            return pd.DataFrame({"ticker": ["AAA", "BBB"], "val": [1.0, 2.0]})

        def normalize(self, df: pd.DataFrame) -> pd.DataFrame:
            out = df.copy()
            out["val_x2"] = out["val"] * 2.0
            return out

    assert "mock_source" in ct.list_adapters()
    assert "cdp_c65" in ct.list_adapters()
    assert "basedosdados" in ct.list_adapters()

    adapter = ct.get_adapter("mock_source")
    loaded = adapter.load()
    assert loaded is not None
    assert list(loaded["val_x2"]) == [2.0, 4.0]


def test_custom_binding_value_seed_and_column_aliasing_precedence(tmp_path):
    panel = _make_framework_panel(seed=101)
    # Remap binding_value=2 -> 9, transitional=0 -> 5, and add a custom unit column
    # while keeping a stale/conflicting `ticker` column to test precedence.
    panel["firm_id"] = panel["ticker"] + "_CUSTOM"
    panel["ticker"] = "STALE_DUPLICATE"
    panel["RegimeCustom"] = panel["Regime"].replace({2: 9, 0: 5})

    spec_a = _carbon_spec(
        unit_col="firm_id",
        regime_col="RegimeCustom",
        binding_value=9,
        transitional_value=5,
        reps=39,
        seed=11,
        export_formats=["csv"],
    )
    spec_b = _carbon_spec(
        unit_col="firm_id",
        regime_col="RegimeCustom",
        binding_value=9,
        transitional_value=5,
        reps=39,
        seed=11,
        export_formats=["csv"],
    )
    res_a = ct.Study(spec_a).run(panel=panel)
    res_b = ct.Study(spec_b).run(panel=panel)

    assert res_a.manifest.attrition["raw_firms"] == 60
    assert res_a.manifest.attrition["stacked_rows"] > 0
    assert res_a.stacked_panel["ticker"].iloc[0].endswith("_CUSTOM")
    pd.testing.assert_frame_equal(
        res_a.tables["stacked_did"],
        res_b.tables["stacked_did"],
    )


def test_manifest_verify_without_market_columns(tmp_path):
    panel = _make_framework_panel(seed=303).drop(
        columns=["Shock_t1", "CoE_EP_proxy_t1", "TobinsQ_t1", "EqVol_t1"]
    )
    spec = _carbon_spec(reps=29, seed=7, export_formats=["csv"])
    res = ct.Study(spec).run(panel=panel)
    assert "leadlag" not in res.tables

    out_dir = res.export(tmp_path / "no_market_out", include_report=True)
    ver = ct.RunManifest.verify(out_dir / "run_manifest.json", check_inputs=False)
    assert ver["ok"], f"Expected verification to pass without market columns, got: {ver['errors']}"

    # A recorded table that disappears fails verification.
    (out_dir / "stacked_did.csv").unlink()
    ver = ct.RunManifest.verify(out_dir / "run_manifest.json", check_inputs=False)
    assert any("Missing recorded table: stacked_did.csv" in e for e in ver["errors"])


def test_resolve_paths_and_raw_panel_hash_and_custom_iv_and_adapters(tmp_path):
    from causaterra.core.manifest import sha256_bytes

    # 1. StudySpec.resolve_paths()
    spec_paths = ct.StudySpec(panel_path="rel/panel.csv", out_dir="rel/out")
    p_res, o_res = spec_paths.resolve_paths(tmp_path)
    assert p_res == tmp_path / "rel" / "panel.csv"
    assert o_res == tmp_path / "rel" / "out"
    p_ovr, o_ovr = spec_paths.resolve_paths(
        tmp_path,
        panel_override=Path("/abs/p.csv"),
        out_dir_override=Path("/abs/o"),
    )
    assert p_ovr == Path("/abs/p.csv")
    assert o_ovr == Path("/abs/o")

    # 2. Register a mock overlay adapter keyed on (ticker, year)
    panel = _make_framework_panel(seed=404)
    rng = np.random.default_rng(404)
    panel["custom_iv"] = rng.normal(0, 1, size=len(panel))
    panel["custom_endog"] = 0.8 * panel["custom_iv"] + rng.normal(0, 0.2, size=len(panel))
    panel["CoE_EP_proxy_t1"] = 0.5 * panel["custom_endog"] + rng.normal(0, 0.2, size=len(panel))

    @ct.register_adapter("mock_overlay")
    class MockOverlayAdapter(ct.BaseDataAdapter):
        def fetch(self, **kwargs):
            return pd.DataFrame(
                {
                    "ticker": ["F000", "F001"],
                    "year": [2020, 2021],
                    "mock_overlay_col": [123.0, 456.0],
                }
            )

    expected_raw_hash = sha256_bytes(panel.to_csv(index=False).encode("utf-8"))

    spec = _carbon_spec(
        unit_col="ticker",
        preset_options={"iv_endog": ["custom_endog"], "iv_instruments": ["custom_iv"]},
        adapters=["mock_overlay"],
        reps=19,
        seed=17,
        export_formats=["csv"],
    )
    res = ct.Study(spec).run(panel=panel)

    # Raw hash recorded before compute_cmw / adapter overlays
    assert res.manifest.input_files[0]["sha256"] == expected_raw_hash
    # Overlay column merged onto panel
    assert "mock_overlay_col" in res.panel.columns
    assert res.panel.loc[(res.panel["ticker"] == "F000") & (res.panel["year"] == 2020), "mock_overlay_col"].iloc[0] == 123.0
    # Custom IV produced iv_2sls with custom_endog
    assert "iv_2sls" in res.tables
    assert "custom_endog" in set(res.tables["iv_2sls"]["term"])


def test_quickstart_synthetic_example(tmp_path):
    import importlib.util

    qs_path = Path(__file__).resolve().parent.parent / "examples" / "quickstart_synthetic.py"
    spec = importlib.util.spec_from_file_location("quickstart_synthetic", qs_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    out_dir = tmp_path / "quickstart_out"
    ver = mod.main(out_dir=out_dir, reps=19)
    assert ver["ok"]
    assert (out_dir / "replication_report.md").exists()
    assert (out_dir / "iv_2sls.csv").exists()


def test_free_data_gap_closure_adapters(tmp_path):
    # Ensure all 5 new adapters are registered
    registered = set(ct.list_adapters())
    for name in (
        "sbti_targets",
        "public_enforcement",
        "gdelt_controversy",
        "yfinance_earnings_history",
        "fred_synthetic_oas",
    ):
        assert name in registered, f"Missing adapter: {name}"

    # 1. SBTiTargetsAdapter (offline CSV)
    sbti_csv = tmp_path / "sbti.csv"
    pd.DataFrame(
        {
            "company_name": ["Firm A", "Firm B"],
            "scope": ["1, 2, 3", "1, 2"],
            "target_classification": ["Net-Zero", "1.5C"],
            "date_published": ["2024-03-15", "2023-06-01"],
        }
    ).to_csv(sbti_csv, index=False)
    sbti_df = ct.get_adapter("sbti_targets", path=sbti_csv).load()
    assert list(sbti_df["sbti_scope3_target"]) == [1, 0]
    assert list(sbti_df["sbti_net_zero"]) == [1, 0]
    assert list(sbti_df["year"]) == [2024, 2023]

    # 2. PublicEnforcementAdapter (offline CSV)
    enf_csv = tmp_path / "enf.csv"
    pd.DataFrame(
        {
            "ticker": ["AAA", "BBB"],
            "year": [2024, 2024],
            "penalty_usd": [250000.0, 0.0],
            "enforcement_count": [2, 0],
        }
    ).to_csv(enf_csv, index=False)
    enf_df = ct.get_adapter("public_enforcement", path=enf_csv).load()
    assert list(enf_df["Shock_t1"]) == [1, 0]

    # 3. GDELTControversyAdapter (graceful None when unconfigured + query builder + normalize)
    gdelt = ct.get_adapter("gdelt_controversy", salience_threshold=5)
    assert gdelt.fetch(company_name="Acme Corp", country_code="US") is None
    sql = gdelt.build_query("Acme Corp", "US", start_year=2020, end_year=2025)
    assert "acme corp" in sql.lower() and "gdelt-bq.gdeltv2.gkg" in sql
    gdelt_norm = gdelt.load(
        df=pd.DataFrame({"ticker": ["AAA", "BBB"], "year": [2024, 2024], "gdelt_env_mentions": [8, 2]})
    )
    assert list(gdelt_norm["Shock_gdelt_t1"]) == [1, 0]

    # 4. YFinanceEarningsHistoryAdapter (offline earnings_history fixture)
    yf_hist = pd.DataFrame(
        {
            "ticker": ["AAA", "AAA", "AAA"],
            "quarter": ["2024-03-31", "2024-06-30", "2024-09-30"],
            "epsActual": [1.10, 0.95, 1.20],
            "epsEstimate": [1.00, 1.00, 1.00],
        }
    )
    yf_norm = ct.get_adapter("yfinance_earnings_history").load(df=yf_hist)
    assert "Disp_eps_surprise_t1" in yf_norm.columns
    assert len(yf_norm) == 1 and yf_norm["Disp_eps_surprise_t1"].iloc[0] > 0

    # 5. FREDSyntheticOASAdapter (offline OAS + panel fixture)
    oas_df = pd.DataFrame(
        {
            "year": [2024, 2024],
            "synth_rating": ["AAA", "HY"],
            "oas_bps": [45.0, 380.0],
        }
    )
    panel_df = pd.DataFrame(
        {
            "ticker": ["AAA", "BBB"],
            "year": [2024, 2024],
            "interest_coverage": [15.0, 1.8],
        }
    )
    oas_norm = ct.get_adapter("fred_synthetic_oas").load(oas_df=oas_df, panel_df=panel_df)
    assert list(oas_norm["synth_rating"]) == ["AAA", "HY"]
    assert list(oas_norm["Spread_synth_oas_t1"]) == [45.0, 380.0]



def test_cli_runs_a_study_folder_outside_the_package(tmp_path):
    """A study keeps its config, data and outputs in its own folder; CausaTerra writes nothing else."""
    from causaterra.cli import run_study_cli

    study = tmp_path / "my_study"
    (study / "data").mkdir(parents=True)
    _make_framework_panel(seed=505).to_csv(study / "data" / "panel.csv", index=False)
    (study / "study.yaml").write_text(
        "panel: data/panel.csv\nout_dir: outputs\nreps: 9\nexport_formats: [csv]\n"
        "controls: [ln_Assets, roa]\n"
        "analyses:\n"
        "  - {name: did, outcomes: [CMW], heterogeneity: HighPhysCarbon_ex_ante}\n"
        "  - {name: coverage}\n",
        encoding="utf-8",
    )
    pkg_root = Path(ct.__file__).resolve().parent
    before = {p for p in pkg_root.rglob("*") if "__pycache__" not in p.parts}

    assert run_study_cli(["--config", str(study / "study.yaml")]) == 0

    out = study / "outputs"
    assert (out / "did.csv").exists() and (out / "coverage.csv").exists()
    assert (out / "run_manifest.json").exists() and (out / "replication_report.md").exists()
    assert verify_manifest_cli(["--manifest", str(out / "run_manifest.json")]) == 0
    after = {p for p in pkg_root.rglob("*") if "__pycache__" not in p.parts}
    assert after == before
