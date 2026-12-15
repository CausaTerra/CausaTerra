"""Data home, source registry, panel assembly and study extraction."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from causaterra.cli import extract_cli
from causaterra.core.regime import code_regime
from causaterra.packs.carbon_accounting.assemble import FinancialBackfill, Overlay, PanelRecipe, assemble_panel
from causaterra.warehouse import DataHome, Source, SourceUnavailable, build_order, ingest, register_source

FIN = ["totalAssets", "totalRevenue", "roa", "leverage", "capex_intensity", "rnd_intensity", "tobins_q", "ann_equity_vol_5y"]


def _write_processed(d: Path) -> None:
    """A minimal processed folder: two financial sources, emissions, categories, EU panel, an overlay."""
    d.mkdir(parents=True, exist_ok=True)
    base = pd.DataFrame(
        {"ticker": ["A", "A", "B", "B", "Z"], "fiscal_year": [2018, 2019, 2018, 2019, 2019],
         **{c: np.nan for c in FIN}}
    )
    base.loc[0, "totalAssets"] = 100.0
    base.loc[1, ["totalAssets", "roa"]] = [110.0, 0.05]
    base.to_csv(d / "free_firm_financials_panel.csv", index=False)
    pd.DataFrame(
        {"ticker": ["A", "B", "B"], "year": [2019, 2018, 2019], "sf_totalAssets": [999.0, 0.0, 50.0],
         "sf_totalRevenue": [1.0, 2.0, 3.0], "sf_netIncome": [9.0, 1.0, 5.0], "sf_totalDebt": [1.0, 1.0, 10.0]}
    ).to_csv(d / "simfin_historical_financials.csv", index=False)
    pd.DataFrame(
        {"ticker": ["A", "A", "B", "B", "B"], "reporting_year": [2018, 2019, 2018, 2019, 2019],
         "filing_year": [2019, 2020, 2019, 2020, 2021],
         "total_s1_emissions_ghg": [10.0, np.nan, 1.0, 2.0, 3.0], "total_s2_lb_emissions_ghg": [5.0, 5.0, 1.0, 1.0, 1.0],
         "total_s3_emissions_ghg": [100.0, 120.0, np.nan, 30.0, 40.0], "SpendShare_base": [0.0, 0.0, np.nan, 0.5, 0.5],
         "assur_level": ["reasonable", "limited", None, None, "limited"], "assur_provider": ["KPMG", "DNV", None, None, "EY"],
         "jurisdiction": ["dropped"] * 5}
    ).to_csv(d / "nzdpu_firm_year_panel.csv", index=False)
    pd.DataFrame(
        {"ticker": ["A"] * 4, "reporting_year": [2018, 2018, 2019, 2019], "cat_num": [1, 2, 1, 3], "emissions_ghg": [1.0] * 4}
    ).to_csv(d / "nzdpu_scope3_categories.csv", index=False)
    pd.DataFrame(
        {"ticker": ["A", "C"], "year": [2019, 2019], "scope1_tco2e": [11.0, 7.0], "scope2_loc_tco2e": [6.0, 1.0],
         "energy_total_mwh": [40.0, np.nan], "gov_climate_remun_pct": [np.nan, np.nan], "scope1_tco2e_scale_flag": [0, 0]}
    ).to_csv(d / "eu_osf_esg_panel_clean.csv", index=False)
    pd.DataFrame({"ticker": ["A", "B"], "year": [2019, 2019], "Shock_t1": [1, 0], "extra": [3.0, 4.0]}).to_csv(
        d / "shocks.csv", index=False
    )


def _universe(path: Path) -> Path:
    pd.DataFrame(
        {"ticker": ["A", "B"], "company_hint": ["a", "b"], "jurisdiction": ["X", "Y"],
         "sector": ["Steel", "Retail"], "cohort_role": ["Treated (2019)", "Control"]}
    ).to_csv(path, index=False)
    return path


RULES = [{"jurisdiction": "X", "cohort_contains": "2019", "start": 2019, "regime": 2}]


def test_assemble_panel_rules(tmp_path):
    proc = tmp_path / "processed"
    _write_processed(proc)
    recipe = PanelRecipe(
        processed_dir=proc, universe=_universe(tmp_path / "u.csv"), regime_rules=RULES, ex_ante_base_years=[2018],
        overlays=[Overlay("shocks.csv")],
    )
    p = assemble_panel(recipe).set_index(["ticker", "year"])
    # Only universe firms: Z (financials only) and C (EU only) are outside it.
    assert sorted(p.index) == [("A", 2018), ("A", 2019), ("B", 2018), ("B", 2019)]
    # Backfill fills gaps only; SimFin's 999 never overrides the base 110; zero assets -> no ratio.
    assert p.loc[("A", 2019), "totalAssets"] == 110.0 and p.loc[("A", 2019), "roa"] == 0.05
    assert p.loc[("B", 2019), "totalAssets"] == 50.0 and p.loc[("B", 2019), "roa"] == 0.1
    assert np.isnan(p.loc[("B", 2018), "roa"]) and p.loc[("B", 2018), "leverage"] != p.loc[("B", 2018), "leverage"]
    assert p.loc[("A", 2019), "Assets_t_minus_1"] == 100.0
    # Latest filing wins; Scope 1 falls back to the EU panel, then is carried forward.
    assert p.loc[("B", 2019), "total_s1_emissions_ghg"] == 3.0
    assert p.loc[("A", 2019), "S1_tco2e"] == 11.0
    assert p.loc[("A", 2019), "CAR"] == 0.5
    assert p["Regime"].to_dict() == {("A", 2018): 0, ("A", 2019): 2, ("B", 2018): 0, ("B", 2019): 0}
    assert p.loc[("A", 2019), "Assur_Engineering"] == 1 and p.loc[("B", 2019), "Assur_Big4"] == 1
    assert p.loc[("A", 2019), "Shock_t1"] == 1 and p.loc[("B", 2019), "extra"] == 4.0
    assert {"S3_physical_matched", "HighPhysCarbon_ex_ante", "S3_disclosed_matched"} <= set(p.columns)


def test_assemble_overlay_max_and_coalesce(tmp_path):
    proc = tmp_path / "processed"
    _write_processed(proc)
    pd.DataFrame({"ticker": ["A", "B"], "year": [2019, 2018], "Shock_t1": [0, 1], "lei_alt": ["L1", "L2"]}).to_csv(
        proc / "more.csv", index=False
    )
    recipe = PanelRecipe(
        processed_dir=proc, universe=_universe(tmp_path / "u.csv"),
        overlays=[Overlay("shocks.csv"), Overlay("more.csv", max_columns=["Shock_t1"], coalesce={"extra": ["lei_alt"]})],
        backfills=[FinancialBackfill("simfin_historical_financials.csv", "sf", zero_assets="nonzero", ratios={"roa": "netIncome"})],
    )
    p = assemble_panel(recipe).set_index(["ticker", "year"])
    assert "Regime" not in p.columns
    assert p["Shock_t1"].to_dict() == {("A", 2018): 0, ("A", 2019): 1, ("B", 2018): 1, ("B", 2019): 0}
    assert p.loc[("B", 2018), "extra"] == "L2"


def test_regime_rules_from_csv_keep_text_labels(tmp_path):
    path = tmp_path / "rules.csv"
    path.write_text("jurisdiction,cohort_contains,start,end,regime\nX,2019,2019,,2\nY,,2019,2019,1\n", encoding="utf-8")
    panel = pd.DataFrame({"jurisdiction": ["X", "X", "Y"], "cohort_role": ["c 2019", "c 2020", None], "year": [2019, 2019, 2019]})
    assert code_regime(panel, path).tolist() == [2, 0, 1]


def test_data_home_catalog_and_credentials(tmp_path, monkeypatch):
    home = DataHome(tmp_path / "home")
    home.root.mkdir(parents=True)
    (home.root / ".env").write_text('API_KEY="abc"\n# comment\n', encoding="utf-8")
    monkeypatch.delenv("API_KEY", raising=False)
    assert home.credential("API_KEY") == "abc"
    monkeypatch.setenv("API_KEY", "env-wins")
    assert home.credential("API_KEY") == "env-wins"
    f = home.raw("demo") / "x.csv"
    f.write_bytes(b"a\n1\n")
    entry = home.record("demo", "fetch", [f], provider="Demo")
    assert entry["files"]["raw/demo/x.csv"]["bytes"] == 4
    assert home.catalog()["demo"]["fetch"]["provider"] == "Demo"
    monkeypatch.setenv("CAUSATERRA_HOME", str(tmp_path / "envhome"))
    assert DataHome().root == (tmp_path / "envhome").resolve()
    monkeypatch.delenv("CAUSATERRA_HOME")
    import causaterra

    repo = Path(causaterra.__file__).resolve().parents[2]
    assert DataHome().root == (repo / "data").resolve()


def test_source_registry_ingest_order_and_unavailable(tmp_path):
    calls: list[str] = []

    @register_source
    class _Base(Source):
        name = "test_wh_base"
        outputs = ("test_wh_base.csv",)

        def fetch(self, home, *, refresh=False):
            calls.append("fetch_base")
            p = home.raw(self.name) / "r.csv"
            p.write_text("v\n1\n", encoding="utf-8")
            return [p]

        def build(self, home):
            calls.append("build_base")
            out = home.processed / "test_wh_base.csv"
            pd.read_csv(home.raw(self.name) / "r.csv").to_csv(out, index=False)
            return [out]

    @register_source
    class _Child(Source):
        name = "test_wh_child"
        depends_on = ("test_wh_base",)

        def build(self, home):
            calls.append("build_child")
            return []

    @register_source
    class _Keyed(Source):
        name = "test_wh_keyed"
        credentials = ("TEST_WH_NO_SUCH_KEY",)

        def build(self, home):
            self.require(home)
            return []

    @register_source
    class _AfterKeyed(Source):
        name = "test_wh_after_keyed"
        depends_on = ("test_wh_keyed",)

        def build(self, home):
            return []

    assert build_order(["test_wh_child"]) == ["test_wh_base", "test_wh_child"]
    home = DataHome(tmp_path / "home")
    status = ingest(home, ["test_wh_child", "test_wh_after_keyed"])
    assert calls == ["fetch_base", "build_base", "build_child"]
    assert status["test_wh_base"] == status["test_wh_child"] == "ok"
    assert status["test_wh_keyed"].startswith("unavailable") and "TEST_WH_NO_SUCH_KEY" in status["test_wh_keyed"]
    assert status["test_wh_after_keyed"].startswith("skipped")
    assert set(home.catalog()["test_wh_base"]) == {"fetch", "build"}
    calls.clear()
    ingest(home, ["test_wh_base"], fetch=False)
    assert calls == ["build_base"]
    with pytest.raises(SourceUnavailable):
        _Keyed().require(home)


def test_extract_cli_writes_panel_and_provenance_to_study(tmp_path):
    home = DataHome(tmp_path / "home")
    _write_processed(home.processed)
    study = tmp_path / "study"
    (study / "data").mkdir(parents=True)
    _universe(study / "data" / "universe.csv")
    (study / "data" / "rules.csv").write_text("jurisdiction,cohort_contains,start,end,regime\nX,2019,2019,,2\n", encoding="utf-8")
    pd.DataFrame({"ticker": ["A"], "year": [2018], "note": ["study-only"]}).to_csv(study / "data" / "own.csv", index=False)
    (study / "study.yaml").write_text(
        "extract:\n"
        "  universe: data/universe.csv\n"
        "  regime_rules: data/rules.csv\n"
        "  ex_ante_base_years: [2018]\n"
        "  overlays:\n"
        "    - {file: shocks.csv}\n"
        "    - {file: data/own.csv, study: true}\n"
        "  years: [2019, 2019]\n"
        "  columns: [ticker, year, Regime, S1_tco2e, Shock_t1, note]\n"
        "  out: data/panel.csv\n",
        encoding="utf-8",
    )
    assert extract_cli(["--config", str(study / "study.yaml"), "--home", str(home.root)]) == 0
    panel = pd.read_csv(study / "data" / "panel.csv")
    assert list(panel.columns) == ["ticker", "year", "Regime", "S1_tco2e", "Shock_t1", "note"]
    assert panel["year"].unique().tolist() == [2019]
    assert panel.set_index("ticker")["Regime"].to_dict() == {"A": 2, "B": 0}
    prov = json.loads((study / "data" / "panel.csv.provenance.json").read_text(encoding="utf-8"))
    assert prov["panel"]["rows"] == 2 and "nzdpu_firm_year_panel.csv" in prov["processed_files"]
    assert not any(p.name == "panel.csv" for p in home.root.rglob("*"))  # nothing written into the data home


def test_extract_rejects_unknown_keys(tmp_path):
    from causaterra.warehouse import extract_panel

    with pytest.raises(ValueError, match="Unknown extract keys"):
        extract_panel({"universe": "u.csv", "out": "p.csv", "tickers": []}, study_dir=tmp_path, home=DataHome(tmp_path))
