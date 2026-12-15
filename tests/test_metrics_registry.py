"""Tests for the metric registry and for running the causal core on a non-carbon-accounting panel."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import causaterra as ct
from causaterra.core.metrics import metric_for_column


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def test_builtin_carbon_accounting_metrics_registered():
    names = ct.list_metrics(pillar="carbon_accounting")
    assert {"carbon_measurement_wedge", "ln_assets"} <= set(names)
    cmw = metric_for_column("CMW")
    assert cmw is not None and cmw.name == "carbon_measurement_wedge"
    assert cmw.pillar == "carbon_accounting"
    assert cmw.direction == {"CMW": 0, "Delta_S3": 0}
    assert metric_for_column("not_a_metric_column") is None


def test_resolve_deduplicates_and_ignores_raw_columns():
    resolved = ct.resolve_metrics(["CMW", "Delta_S3", "roa", "carbon_measurement_wedge", "ln_Assets"])
    assert [m.name for m in resolved] == ["carbon_measurement_wedge", "ln_assets"]


def test_register_metric_validation():
    with pytest.raises(ValueError, match="pillar"):
        ct.register_metric("bad_pillar", pillar="astrology", requires=(), produces=("x",))(lambda d: d)
    with pytest.raises(ValueError, match="direction"):
        ct.register_metric("bad_dir", pillar="general", requires=(), produces=("x2",), direction=5)(lambda d: d)
    with pytest.raises(ValueError, match="already produced"):
        ct.register_metric("dup_cmw", pillar="general", requires=(), produces=("CMW",))(lambda d: d)


def test_compute_metrics_strict_provided_and_lenient():
    metric = ct.get_metric("carbon_measurement_wedge")
    bare = pd.DataFrame({"ticker": ["A"], "year": [2020]})

    with pytest.raises(ct.MetricInputError, match="S3_disclosed_matched"):
        ct.compute_metrics(bare, [metric])

    provided = bare.assign(CMW=[0.1], Delta_S3=[0.0])
    out, status = ct.compute_metrics(provided, [metric])
    assert status == {"carbon_measurement_wedge": "provided"}
    assert out["CMW"].iloc[0] == 0.1

    out, status = ct.compute_metrics(bare, [metric], lenient=["carbon_measurement_wedge"])
    assert status == {"carbon_measurement_wedge": "skipped"}
    assert "CMW" not in out.columns


@pytest.mark.filterwarnings("ignore:invalid value encountered in log:RuntimeWarning")
def test_compute_cmw_wrapper_matches_split_metrics():
    rng = np.random.default_rng(0)
    df = pd.DataFrame(
        {
            "S3_disclosed_matched": rng.uniform(0, 100, 50),
            "S3_physical_matched": rng.uniform(1, 100, 50),
            "Assets_t_minus_1": rng.uniform(1, 10, 50),
            "totalAssets": rng.uniform(-1, 10, 50),
        }
    )
    wrapped = ct.compute_cmw(df)
    split, status = ct.compute_metrics(df, ct.resolve_metrics(["CMW", "ln_Assets"]))
    assert status == {"carbon_measurement_wedge": "computed", "ln_assets": "computed"}
    pd.testing.assert_frame_equal(wrapped, split)


# ---------------------------------------------------------------------------
# Domain-agnostic run: a climate-style panel with no carbon-accounting columns
# ---------------------------------------------------------------------------

TRUE_ATT = -0.20


@ct.register_metric(
    "test_flood_loss_ratio",
    pillar="climate",
    requires=("flood_damage", "asset_value"),
    produces=("FloodLoss",),
    unit_key="asset",
    direction=-1,
    units={"FloodLoss": "share of asset value"},
)
def _flood_loss_ratio(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["FloodLoss"] = out["flood_damage"] / out["asset_value"]
    return out


def _climate_panel(seed: int = 7, n_assets: int = 120) -> pd.DataFrame:
    """Assets in regions adopting an adaptation mandate in 2021 / 2023 / never."""
    rng = np.random.default_rng(seed)
    regions = {"R_A": 2021, "R_B": 2023, "R_C": 2023, "R_D": None, "R_E": None, "R_F": None}
    names = list(regions)
    rows = []
    for i in range(n_assets):
        region = names[i % len(names)]
        adopt = regions[region]
        coastal = int(rng.random() < 0.5)
        sector = ["Logistics", "Retail", "Energy"][int(rng.integers(3))]
        asset_fe = rng.normal(0.0, 0.05)
        value = float(rng.uniform(5e6, 5e7))
        for yr in range(2017, 2026):
            treated = int(adopt is not None and yr >= adopt)
            loss = 0.30 + asset_fe + 0.01 * (yr - 2017) + TRUE_ATT * treated + rng.normal(0.0, 0.02)
            rows.append(
                {
                    "asset_id": f"AS{i:03d}",
                    "year": yr,
                    "region": region,
                    "sector": sector,
                    "PolicyRegime": 2 if treated else 0,
                    "CoastalExposure": coastal,
                    "flood_damage": loss * value,
                    "asset_value": value,
                }
            )
    return pd.DataFrame(rows)


def test_study_runs_on_non_accounting_panel(tmp_path):
    panel = _climate_panel()
    assert not any(c.startswith("S3_") for c in panel.columns)

    spec = ct.StudySpec(
        panel_path=None,
        out_dir=str(tmp_path / "out"),
        unit_col="asset_id",
        time_col="year",
        sector_col="sector",
        jurisdiction_col="region",
        regime_col="PolicyRegime",
        preset="carbon_accounting",
        preset_options={
            "outcomes": ["FloodLoss"],
            "event_study_outcomes": ["FloodLoss"],
            "market_outcomes": [],
            "moderators": [],
            "heterogeneity": "CoastalExposure",
        },
        controls=["ln_Assets"],  # no totalAssets in panel -> lenient skip
        reps=19,
        seed=1,
        export_formats=["csv"],
    )
    result = ct.Study(spec).run(panel=panel)

    # The preset's default exposure and IV columns (CMW) resolve to the carbon-accounting
    # metric, which is skipped leniently because the panel has no Scope 3 inputs.
    assert result.manifest.attrition["metrics"] == {
        "test_flood_loss_ratio": "computed",
        "carbon_measurement_wedge": "skipped",
        "ln_assets": "skipped",
    }
    assert "CMW" not in result.panel.columns
    assert sorted(result.manifest.attrition["stacked_cohorts"]) == [2021, 2023]

    t3 = result.tables["stacked_did"]
    att = t3.loc[(t3["outcome"] == "FloodLoss") & (t3["term"] == "Treat_x_Post"), "coef"]
    assert len(att) == 1
    assert att.iloc[0] == pytest.approx(TRUE_ATT, abs=0.02)

    assert set(t3["term"]) >= {"Post_x_CoastalExposure", "Treat_x_Post_x_CoastalExposure"}

    t2 = result.tables["coverage"]
    assert "cmw_obs" not in t2.columns
    assert "leadlag" not in result.tables
    assert "heckman" not in result.tables


def test_strict_outcome_metric_missing_inputs_raises():
    panel = _climate_panel().drop(columns=["flood_damage"])
    spec = ct.StudySpec(
        panel_path=None,
        unit_col="asset_id",
        jurisdiction_col="region",
        regime_col="PolicyRegime",
        analyses=[{"name": "did", "outcomes": ["FloodLoss"]}],
        reps=0,
    )
    with pytest.raises(ct.MetricInputError, match="flood_damage"):
        ct.Study(spec).run(panel=panel)
