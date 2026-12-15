"""Tests for the analysis registry and for studies driven by an explicit `analyses` list."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import causaterra as ct
from causaterra.analyses import AnalysisContext, Table, get_analysis, list_analyses, register_analysis
from causaterra.analyses.presets import expand_preset, get_preset, list_presets, register_preset

TRUE_ATT = 0.15


def _greenops_panel(seed: int = 3, n_units: int = 90) -> pd.DataFrame:
    """Services in regions adopting a carbon-aware scheduling rule in 2021 / 2023 / never.

    No carbon-accounting columns and no heterogeneity column: the study must run on the
    core keys plus its own outcome alone.
    """
    rng = np.random.default_rng(seed)
    regions = {"EU": 2021, "UK": 2023, "SG": 2023, "US": None, "JP": None, "AU": None}
    names = list(regions)
    rows = []
    for i in range(n_units):
        region = names[i % len(names)]
        adopt = regions[region]
        sector = ["Storage", "Compute", "Network"][int(rng.integers(3))]
        unit_fe = rng.normal(0.0, 0.1)
        for yr in range(2017, 2026):
            treated = int(adopt is not None and yr >= adopt)
            rows.append(
                {
                    "service": f"SV{i:03d}",
                    "year": yr,
                    "region": region,
                    "sector": sector,
                    "Rule": 2 if treated else 0,
                    "renewable_share": 0.4 + unit_fe + 0.01 * (yr - 2017) + TRUE_ATT * treated + rng.normal(0.0, 0.02),
                }
            )
    return pd.DataFrame(rows)


def _spec(tmp_path, analyses, **kw) -> ct.StudySpec:
    base = dict(
        panel_path=None,
        out_dir=str(tmp_path / "out"),
        unit_col="service",
        jurisdiction_col="region",
        regime_col="Rule",
        reps=19,
        seed=1,
        export_formats=["csv", "md"],
        controls=[],
        analyses=analyses,
    )
    base.update(kw)
    return ct.StudySpec(**base)


def test_builtin_analyses_registered():
    assert set(list_analyses()) >= {
        "descriptives", "coverage", "did", "psm", "eb_balance", "event_study",
        "moderation", "placebo_loo", "heckman", "leadlag", "iv",
    }
    assert get_analysis("did").needs_stacked
    assert not get_analysis("coverage").needs_stacked


def test_carbon_accounting_preset_entries_are_valid():
    assert "carbon_accounting" in list_presets()
    entries = expand_preset("carbon_accounting")
    names = [e["table"] for e in entries]
    assert names[0] == "descriptive_stats"
    assert "iv_2sls" in names and "heckman" in names
    for entry in entries:
        ct.analyses.check_entry(entry)
    # A custom heterogeneity column names its own terms unless a label is given.
    did = next(e for e in expand_preset("carbon_accounting", {"heterogeneity": "Coastal"}) if e["name"] == "did")
    assert did["heterogeneity_label"] == "Coastal"
    with pytest.raises(ValueError, match="does not accept"):
        get_preset("carbon_accounting").entries({"no_such_option": ["CMW"]})


def test_spec_rejects_unknown_keys_and_orphan_preset_options():
    with pytest.raises(ValueError, match="Unknown StudySpec keys"):
        ct.StudySpec.from_dict({"outcomes": {"main": ["CMW"]}})
    with pytest.raises(ValueError, match="no preset"):
        ct.StudySpec(preset_options={"outcomes": ["y"]})
    with pytest.raises(KeyError, match="Unknown preset"):
        ct.StudySpec(preset="nope")


def test_study_without_analyses_raises():
    with pytest.raises(ValueError, match="names no analyses"):
        ct.Study(ct.StudySpec(unit_col="service", jurisdiction_col="region", regime_col="Rule")).run(
            panel=_greenops_panel()
        )


def test_spec_rejects_unknown_analysis_and_parameter():
    with pytest.raises(KeyError, match="Unknown analysis"):
        ct.StudySpec(analyses=[{"name": "no_such_analysis"}])
    with pytest.raises(ValueError, match="does not accept"):
        ct.StudySpec(analyses=[{"name": "did", "outcomes": ["y"], "bogus": 1}])
    with pytest.raises(ValueError, match="'name'"):
        ct.StudySpec(analyses=[{"outcomes": ["y"]}])


def test_custom_analyses_run_without_carbon_accounting_or_heterogeneity_columns(tmp_path):
    panel = _greenops_panel()
    spec = _spec(
        tmp_path,
        [
            {"name": "coverage", "by": "region", "count_cols": {"share_obs": "renewable_share"}},
            {"name": "did", "outcomes": ["renewable_share"]},
            {"name": "event_study", "outcomes": ["renewable_share"], "plot": False},
            {"name": "moderation", "outcome": "renewable_share", "moderators": []},
            {"name": "placebo_loo", "outcome": "renewable_share", "loo_col": "region"},
        ],
    )
    result = ct.Study(spec).run(panel=panel)

    assert set(result.tables) == {"coverage", "did", "event_study", "moderation", "placebo_loo"}
    assert "did.md" in result._table_files and "coverage.md" in result._table_files
    assert result.manifest.attrition["metrics"] == {}

    did = result.tables["did"]
    assert did["term"].tolist() == ["Treat_x_Post"]
    assert did["coef"].iloc[0] == pytest.approx(TRUE_ATT, abs=0.01)

    ev = result.tables["event_study"]
    # Default pre-trend test uses every lead except the reference period (-1).
    assert ev["pretrend_joint_p"].iloc[0] > 0.01
    assert "Treat_x_tau_m1" not in set(ev["term"])

    pl = result.tables["placebo_loo"]
    assert set(pl.loc[pl["spec"].str.startswith("LOO"), "term"]) == {"Treat_x_Post"}
    placebo = pl[(pl["spec"] == "Placebo_m2yr") & (pl["term"] == "Fake_Treat_x_Post")]
    assert abs(placebo["coef"].iloc[0]) < 0.02

    out = result.export(tmp_path / "exported")
    assert (out / "did.csv").exists() and (out / "run_manifest.json").exists()


def test_heterogeneity_column_becomes_required_only_when_named(tmp_path):
    panel = _greenops_panel()
    spec = _spec(
        tmp_path, [{"name": "did", "outcomes": ["renewable_share"], "heterogeneity": "HighLoad"}]
    )
    with pytest.raises(ValueError, match="HighLoad"):
        ct.Study(spec).run(panel=panel)

    panel["HighLoad"] = (panel["service"].str[-1].astype(int) % 2).astype(int)
    did = ct.Study(spec).run(panel=panel).tables["did"]
    assert did["term"].tolist() == ["Treat_x_Post", "Post_x_HighLoad", "Treat_x_Post_x_HighLoad"]


def test_spec_analyses_round_trip_through_yaml(tmp_path):
    cfg = tmp_path / "study.yaml"
    cfg.write_text(
        "unit_col: service\njurisdiction_col: region\nregime_col: Rule\n"
        "analyses:\n  - {name: did, outcomes: [renewable_share], table: main_did}\n",
        encoding="utf-8",
    )
    spec = ct.StudySpec.from_yaml(cfg)
    assert spec.analyses == [{"name": "did", "outcomes": ["renewable_share"], "table": "main_did"}]
    assert spec.to_dict()["analyses"] == spec.analyses


def test_user_registered_analysis(tmp_path):
    @register_analysis("test_treated_share", needs_stacked=False)
    def _treated_share(ctx: AnalysisContext, *, table: str = "treated_share") -> list[Table]:
        """Share of binding-regime rows per year."""
        out = ctx.panel.groupby("year")["Regime"].apply(lambda s: float((s == ctx.binding_value).mean()))
        return [Table(table, out.rename("share").reset_index())]

    spec = _spec(tmp_path, [{"name": "test_treated_share"}], export_formats=["csv"])
    share = ct.Study(spec).run(panel=_greenops_panel()).tables["treated_share"]
    assert share.loc[share["year"] == 2017, "share"].iloc[0] == 0.0
    assert share.loc[share["year"] == 2025, "share"].iloc[0] == pytest.approx(0.5)


def test_register_preset():
    class _TwoTables:
        @staticmethod
        def resolve_options(options=None):
            return {"outcome": "renewable_share", **(options or {})}

        @classmethod
        def entries(cls, options=None):
            o = cls.resolve_options(options)
            return [{"name": "did", "outcomes": [o["outcome"]]}, {"name": "coverage", "by": "region"}]

    register_preset("test_greenops_basic", _TwoTables)
    with pytest.raises(TypeError):
        register_preset("broken", object())

    spec = ct.StudySpec(
        unit_col="service", jurisdiction_col="region", regime_col="Rule", preset="test_greenops_basic",
        analyses=[{"name": "event_study", "outcomes": ["renewable_share"], "plot": False}],
        reps=9, export_formats=["csv"],
    )
    result = ct.Study(spec).run(panel=_greenops_panel())
    assert list(result.tables) == ["did", "coverage", "event_study"]
