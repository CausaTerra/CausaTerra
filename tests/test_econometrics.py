"""Synthetic econometric unit tests for 03_run_econometrics.py."""

import importlib
import numpy as np
import pandas as pd

from causaterra.packs.carbon_accounting import compute_cmw

econ = importlib.import_module("causaterra.econometrics")


def _make_synthetic_stacked_panel(seed: int = 123, true_beta2: float = 0.40) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    jurisdictions = [f"J{j}" for j in range(8)]
    sectors = ["Mat", "Eng", "Fin", "Ret"]
    rows = []
    for i in range(80):
        tk = f"F{i:03d}"
        jur = jurisdictions[i % 8]
        sec = sectors[i % 4]
        high_phys = int(i % 2 == 0)
        firm_fe = rng.normal(0, 0.5)
        cohort = 2024 if jur in ("J0", "J1") else (2026 if jur in ("J2", "J3") else None)
        for yr in range(2020, 2027):
            regime = 2 if (cohort is not None and yr >= cohort) else 0
            treat_post = int(regime == 2)
            y = (
                firm_fe
                + 0.05 * (yr - 2020)
                + 0.10 * treat_post
                + true_beta2 * treat_post * high_phys
                + rng.normal(0, 0.05)
            )
            rows.append(
                {
                    "ticker": tk,
                    "year": yr,
                    "jurisdiction": jur,
                    "sector": sec,
                    "Regime": regime,
                    "HighPhysCarbon_ex_ante": high_phys,
                    "S3_disclosed_matched": 1000.0,
                    "S3_physical_matched": 1000.0 * np.exp(y),
                    "Assets_t_minus_1": 1e6,
                    "totalAssets": 1e6,
                }
            )
    df = pd.DataFrame(rows)
    return compute_cmw(df)


def test_stacked_did_recovers_true_beta2():
    df = _make_synthetic_stacked_panel(true_beta2=0.40)
    st = econ.build_stacked_panel(df, pre_window=3, post_window=2)
    assert not st.empty
    st["Treat_x_Post"] = st["Treat"] * st["Post"]
    st["Post_x_HighPhys"] = st["Post"] * st["HighPhysCarbon_ex_ante"]
    st["Treat_x_Post_x_HighPhys"] = st["Treat"] * st["Post"] * st["HighPhysCarbon_ex_ante"]

    res = econ.fit_twoway_fe_ols(
        st,
        "CMW",
        ["Treat_x_Post", "Post_x_HighPhys", "Treat_x_Post_x_HighPhys"],
        n_boot=199,
    )
    assert res is not None
    terms = {t["term"]: t for t in res["terms"]}
    assert "Treat_x_Post_x_HighPhys" in terms
    est = terms["Treat_x_Post_x_HighPhys"]["coef"]
    assert abs(est - 0.40) < 0.05, f"Expected ~0.40, got {est}"
    assert terms["Treat_x_Post_x_HighPhys"]["p_wild_webb"] < 0.05


def test_twoway_fe_iv_recovers_slope():
    rng = np.random.default_rng(7)
    rows = []
    for i in range(40):
        for yr in range(2019, 2025):
            u = rng.normal(0, 0.2)
            z = rng.normal(0, 1.0)
            x = 0.8 * z + 0.5 * u + rng.normal(0, 0.1)
            y = 0.6 * x + u + 0.1 * (i % 5)
            rows.append(
                {
                    "ticker": f"T{i}",
                    "jurisdiction": f"J{i % 6}",
                    "ind_year": f"S{i % 3}_{yr}",
                    "y": y,
                    "x": x,
                    "z": z,
                    "ctrl": rng.normal(),
                }
            )
    df = pd.DataFrame(rows)
    res = econ.fit_twoway_fe_iv(df, "y", ["x"], ["z"], ["ctrl"])
    assert res is not None
    assert res["first_stage_f"] > 50
    x_coef = [t["coef"] for t in res["terms"] if t["term"] == "x"][0]
    assert abs(x_coef - 0.60) < 0.10


def test_entropy_balance_matches_treated_means():
    rng = np.random.default_rng(99)
    n = 200
    treat = np.array([1] * 50 + [0] * 150)
    x1 = np.where(treat == 1, rng.normal(2.0, 0.5, n), rng.normal(0.5, 1.0, n))
    x2 = np.where(treat == 1, rng.normal(-1.0, 0.5, n), rng.normal(0.0, 1.0, n))
    df = pd.DataFrame({"treat": treat, "x1": x1, "x2": x2})

    w = econ.entropy_balance_weights(df, "treat", ["x1", "x2"])
    ctrl = df[df["treat"] == 0]
    wc = w[df["treat"] == 0]
    t_mean = df[df["treat"] == 1][["x1", "x2"]].mean().to_numpy()
    c_wmean = np.average(ctrl[["x1", "x2"]].to_numpy(), axis=0, weights=wc)
    assert np.allclose(t_mean, c_wmean, atol=1e-4)

    df["w"] = w
    bal = econ.compute_smd_balance(df, "treat", ["x1", "x2"], weights_col="w")
    assert len(bal) == 2
    assert (bal["smd_weighted"].abs() < 1e-3).all()


def test_propensity_score_match_pairs():
    rng = np.random.default_rng(17)
    n = 120
    treat = np.array([1] * 30 + [0] * 90)
    x1 = np.where(treat == 1, rng.normal(0.8, 0.7, n), rng.normal(0.0, 0.8, n))
    x2 = rng.normal(0.0, 1.0, n)
    df = pd.DataFrame({"treat": treat, "x1": x1, "x2": x2})
    matched = econ.propensity_score_match(df, "treat", ["x1", "x2"], caliper=0.5)
    assert not matched.empty
    assert set(matched["treat"].unique()) == {0, 1}
    assert matched["match_pair_id"].notna().all()


def test_joint_pretrend_ftest_and_heckman_and_schema():
    import pytest

    df = _make_synthetic_stacked_panel(seed=55, true_beta2=0.35)
    meta = econ.validate_panel_schema(df)
    assert meta["n_rows"] == len(df)

    with pytest.raises(ValueError, match="missing columns"):
        econ.validate_panel_schema(df.drop(columns=["Regime"]))

    st = econ.build_stacked_panel(df, pre_window=3, post_window=2)
    st["Treat_x_Post"] = st["Treat"] * st["Post"]
    st["Post_x_HighPhys"] = st["Post"] * st["HighPhysCarbon_ex_ante"]
    st["Treat_x_Post_x_HighPhys"] = st["Treat"] * st["Post"] * st["HighPhysCarbon_ex_ante"]
    st["Treat_x_tau_m3"] = ((st["Treat"] == 1) & (st["rel_time"] == -3)).astype(int)
    st["Treat_x_tau_m2"] = ((st["Treat"] == 1) & (st["rel_time"] == -2)).astype(int)

    ev = econ.fit_twoway_fe_ols(
        st,
        "CMW",
        ["Treat_x_tau_m3", "Treat_x_tau_m2", "Treat_x_Post", "Post_x_HighPhys", "Treat_x_Post_x_HighPhys"],
        n_boot=99,
        joint_test_cols=["Treat_x_tau_m3", "Treat_x_tau_m2"],
    )
    assert ev is not None
    assert ev["joint_df"] == 2
    assert np.isfinite(ev["joint_f"]) and ev["joint_f"] >= 0.0
    assert 0.0 <= ev["joint_p"] <= 1.0

    # Heckman selection test with varying S3_disclosed_matched & covariates
    rng = np.random.default_rng(11)
    st["cov1"] = rng.normal(size=len(st))
    st.loc[rng.random(len(st)) < 0.25, "S3_disclosed_matched"] = 0.0
    hk = econ.fit_heckman_selection(
        st,
        outcome_col="CMW",
        treat_cols=["Treat_x_Post", "Post_x_HighPhys", "Treat_x_Post_x_HighPhys"],
        cov_cols=["cov1"],
        selection_col="S3_disclosed_matched",
        n_boot=49,
    )
    assert hk is not None
    assert any(t["term"] == "IMR" for t in hk["second_stage"]["terms"])


def test_exclude_transitional_controls_and_plot_event_study(tmp_path):
    df = _make_synthetic_stacked_panel(seed=77, true_beta2=0.30)
    # Mark half of never-treated firms as Regime == 1 transitional relief
    never_tks = sorted(df[df["Regime"] == 0]["ticker"].unique())
    trans_tks = set(never_tks[:10])
    df.loc[df["ticker"].isin(trans_tks), "Regime"] = 1

    st_all = econ.build_stacked_panel(df, pre_window=3, post_window=2, exclude_transitional_controls=False)
    st_pure = econ.build_stacked_panel(df, pre_window=3, post_window=2, exclude_transitional_controls=True)
    assert st_pure["ticker"].nunique() < st_all["ticker"].nunique()
    assert not (set(st_pure[st_pure["Treat"] == 0]["ticker"]) & trans_tks)

    ev_df = pd.DataFrame(
        [
            {"outcome": "CMW", "term": "Treat_x_tau_m3", "coef": -0.02, "se_twoway": 0.04, "pretrend_joint_f": 0.45, "pretrend_joint_p": 0.64},
            {"outcome": "CMW", "term": "Treat_x_tau_m2", "coef": 0.01, "se_twoway": 0.03, "pretrend_joint_f": 0.45, "pretrend_joint_p": 0.64},
            {"outcome": "CMW", "term": "Treat_x_tau_0", "coef": 0.25, "se_twoway": 0.05, "pretrend_joint_f": 0.45, "pretrend_joint_p": 0.64},
            {"outcome": "CMW", "term": "Treat_x_tau_1", "coef": 0.32, "se_twoway": 0.06, "pretrend_joint_f": 0.45, "pretrend_joint_p": 0.64},
        ]
    )
    saved = econ.plot_event_study(ev_df, tmp_path, outcome="CMW")
    assert len(saved) == 2
    assert all(p.exists() and p.stat().st_size > 1000 for p in saved)
