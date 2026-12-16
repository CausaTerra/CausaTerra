"""
causaterra.econometrics
Estimator primitives for cohort-stacked difference-in-differences.

- Cohort stacking (Cengiz et al., 2019; Baker et al., 2022) with unit-cohort and
  industry-cohort-year fixed effects absorbed by iterative FWL projection
- Two-way clustered standard errors (Cameron, Gelbach & Miller, 2011)
- Webb (2023) 6-point wild cluster bootstrap p-values for modest cluster counts
- Entropy balancing, propensity-score matching, Heckman two-step, two-way FE 2SLS

Table builders that use these primitives live in `causaterra.analyses`.
"""

from __future__ import annotations

from pathlib import Path
import numpy as np
import pandas as pd
from scipy import optimize, stats

from causaterra.core.portable import plain_name

def webb_six_point_weights(rng: np.random.Generator, n_clusters: int) -> np.ndarray:
    """Webb (2023) 6-point wild cluster bootstrap weights for modest cluster counts."""
    support = np.array([-np.sqrt(1.5), -1.0, -np.sqrt(0.5), np.sqrt(0.5), 1.0, np.sqrt(1.5)])
    return rng.choice(support, size=n_clusters, replace=True)


def winsorize_series(s: pd.Series, lower: float = 0.01, upper: float = 0.99) -> pd.Series:
    """Winsorize a numeric Series at [lower, upper] quantiles, preserving NaNs."""
    valid = s.dropna()
    if valid.empty:
        return s
    lo, hi = valid.quantile([lower, upper])
    return s.clip(lower=lo, upper=hi)


def compute_smd_balance(
    df: pd.DataFrame,
    treat_col: str,
    cov_cols: list[str],
    weights_col: str = "eb_weight",
) -> pd.DataFrame:
    """Compute pre- and post-weighting Standardized Mean Differences (SMD) for covariate balance."""
    req = [treat_col] + cov_cols + ([weights_col] if weights_col in df.columns else [])
    sub = df.dropna(subset=req).copy()
    if sub.empty:
        return pd.DataFrame()
    t_mask = sub[treat_col] == 1
    c_mask = sub[treat_col] == 0
    w_c = sub.loc[c_mask, weights_col].to_numpy(dtype=float) if weights_col in sub.columns else np.ones(c_mask.sum())
    w_c = w_c / max(w_c.sum(), 1e-12)

    rows = []
    for col in cov_cols:
        xt = sub.loc[t_mask, col].to_numpy(dtype=float)
        xc = sub.loc[c_mask, col].to_numpy(dtype=float)
        if len(xt) == 0 or len(xc) == 0:
            continue
        mt, mc_raw = float(np.mean(xt)), float(np.mean(xc))
        mc_w = float(np.sum(w_c * xc))
        pooled_sd = float(np.sqrt(0.5 * (np.var(xt) + np.var(xc))))
        smd_raw = (mt - mc_raw) / pooled_sd if pooled_sd > 1e-12 else 0.0
        smd_w = (mt - mc_w) / pooled_sd if pooled_sd > 1e-12 else 0.0
        rows.append(
            {
                "covariate": col,
                "treat_mean": mt,
                "ctrl_mean_unweighted": mc_raw,
                "ctrl_mean_weighted": mc_w,
                "smd_unweighted": smd_raw,
                "smd_weighted": smd_w,
            }
        )
    return pd.DataFrame(rows)


def propensity_score_match(
    df: pd.DataFrame,
    treat_col: str,
    cov_cols: list[str],
    caliper: float = 0.10,
) -> pd.DataFrame:
    """1:1 nearest-neighbor propensity score matching without replacement within caliper * std(pscore)."""
    sub = df.dropna(subset=[treat_col] + cov_cols).copy()
    if sub.empty or sub[treat_col].nunique() < 2:
        return pd.DataFrame()
    y = (sub[treat_col] == 1).to_numpy(dtype=float)
    X_raw = sub[cov_cols].to_numpy(dtype=float)
    sd = np.where(X_raw.std(axis=0) > 0, X_raw.std(axis=0), 1.0)
    X_std = (X_raw - X_raw.mean(axis=0)) / sd
    X = np.column_stack([np.ones(len(X_std)), X_std])

    def _nll(b: np.ndarray) -> float:
        z = np.clip(X @ b, -30, 30)
        p = 1.0 / (1.0 + np.exp(-z))
        return -float(np.sum(y * np.log(np.clip(p, 1e-9, 1)) + (1 - y) * np.log(np.clip(1 - p, 1e-9, 1)))) + 1e-4 * float(np.sum(b ** 2))

    res = optimize.minimize(_nll, np.zeros(X.shape[1]), method="BFGS")
    pscore = 1.0 / (1.0 + np.exp(-np.clip(X @ res.x, -30, 30)))
    sub["pscore"] = pscore

    max_dist = caliper * float(np.std(pscore)) if caliper > 0 else np.inf
    t_idx = sub.index[sub[treat_col] == 1].tolist()
    c_pool = sub[sub[treat_col] == 0]["pscore"].copy()

    matched_indices = []
    pair_ids = {}
    for pid, ti in enumerate(t_idx, start=1):
        if c_pool.empty:
            break
        tp = float(sub.at[ti, "pscore"])
        dists = (c_pool - tp).abs()
        best_ci = dists.idxmin()
        if float(dists.loc[best_ci]) <= max_dist:
            matched_indices.extend([ti, best_ci])
            pair_ids[ti] = pid
            pair_ids[best_ci] = pid
            c_pool = c_pool.drop(index=best_ci)

    out = sub.loc[matched_indices].copy()
    out["match_pair_id"] = out.index.map(pair_ids)
    return out


def fit_heckman_selection(
    df: pd.DataFrame,
    outcome_col: str,
    treat_cols: list[str],
    cov_cols: list[str],
    selection_col: str,
    fe1_col: str = "unit_cohort",
    fe2_col: str = "ind_cohort_year",
    cluster1_col: str = "jurisdiction",
    cluster2_col: str = "ticker",
    bootstrap_col: str = "jurisdiction",
    n_boot: int = 999,
    seed: int = 42,
    *,
    sector_col: str | None = "sector",
    time_col: str = "year",
    unit_col: str | None = None,
) -> dict | None:
    """
    Two-step Heckman (1979) selection correction:
    1) First-stage probit of selection (`selection_col` > 0, e.g. a disclosed value) on the
       leave-one-out cluster x sector x time peer selection rate (exclusion restriction)
       and the covariates -> inverse Mills ratio (IMR).
    2) Second-stage two-way FE DiD including IMR as an additional control.
    """
    work = df.copy()
    work["_sel"] = (pd.to_numeric(work[selection_col], errors="coerce") > 0).astype(int)

    j_col = cluster1_col if cluster1_col in work.columns else "jurisdiction"
    t_col = time_col if time_col in work.columns else "year"
    if sector_col and sector_col in work.columns:
        grp = work.groupby([j_col, sector_col, t_col])["_sel"]
        g_sum = grp.transform("sum")
        g_cnt = grp.transform("count")
        work["peer_selection_rate"] = np.where(g_cnt > 1, (g_sum - work["_sel"]) / (g_cnt - 1), np.nan)
    else:
        work["peer_selection_rate"] = np.nan
    # Fallback to cluster x time peer rate for singleton sector cells (or when sector_col is absent)
    j_grp = work.groupby([j_col, t_col])["_sel"]
    j_sum = j_grp.transform("sum")
    j_cnt = j_grp.transform("count")
    j_rate = np.where(j_cnt > 1, (j_sum - work["_sel"]) / (j_cnt - 1), np.nan)
    work["peer_selection_rate"] = work["peer_selection_rate"].fillna(pd.Series(j_rate, index=work.index))

    fs_cols = ["peer_selection_rate"] + [c for c in cov_cols if c in work.columns]
    fs_df = work.dropna(subset=fs_cols + ["_sel"]).copy()
    if len(fs_df) < 50 or fs_df["_sel"].nunique() < 2:
        return None

    y_s = fs_df["_sel"].to_numpy(dtype=float)
    X_raw = fs_df[fs_cols].to_numpy(dtype=float)
    sd = np.where(X_raw.std(axis=0) > 0, X_raw.std(axis=0), 1.0)
    X_std = (X_raw - X_raw.mean(axis=0)) / sd
    X = np.column_stack([np.ones(len(X_std)), X_std])

    def _probit_nll(b: np.ndarray) -> float:
        xb = np.clip(X @ b, -8.0, 8.0)
        p = np.clip(stats.norm.cdf(xb), 1e-12, 1.0 - 1e-12)
        return -float(np.sum(y_s * np.log(p) + (1.0 - y_s) * np.log(1.0 - p))) + 1e-4 * float(np.sum(b ** 2))

    opt = optimize.minimize(_probit_nll, np.zeros(X.shape[1]), method="BFGS")
    xb_hat = np.clip(X @ opt.x, -8.0, 8.0)
    imr = stats.norm.pdf(xb_hat) / np.clip(stats.norm.cdf(xb_hat), 1e-6, 1.0)
    work.loc[fs_df.index, "IMR"] = imr

    # Approximate first-stage McFadden pseudo-R2 & peer IV z-stat via Hessian inverse
    p_bar = float(np.mean(y_s))
    ll_null = float(np.sum(y_s * np.log(max(p_bar, 1e-9)) + (1.0 - y_s) * np.log(max(1.0 - p_bar, 1e-9))))
    ll_full = -_probit_nll(opt.x) + 1e-4 * float(np.sum(opt.x ** 2))
    pseudo_r2 = 1.0 - (ll_full / ll_null) if ll_null < 0 else np.nan
    # Exact observed Hessian of the penalised probit NLL (not BFGS's running
    # `hess_inv` approximation, which depends on the optimiser path and so
    # drifts across scipy/BLAS builds). With q = 2y-1 and z = q*xb, the NLL's
    # second derivative in xb is lam*(lam+z), lam = phi(z)/Phi(z); the ridge
    # term 1e-4*sum(b^2) contributes 2e-4*I.
    q = 2.0 * y_s - 1.0
    z_q = q * xb_hat
    lam = stats.norm.pdf(z_q) / np.clip(stats.norm.cdf(z_q), 1e-12, 1.0)
    hess = (X * (lam * (lam + z_q))[:, None]).T @ X + 2e-4 * np.eye(X.shape[1])
    try:
        se_peer = float(np.sqrt(np.linalg.inv(hess)[1, 1]))
    except np.linalg.LinAlgError:
        se_peer = np.nan
    peer_z = float(opt.x[1] / se_peer) if np.isfinite(se_peer) and se_peer > 0 else np.nan

    second = fit_twoway_fe_ols(
        work,
        outcome_col,
        treat_cols + [c for c in cov_cols if c in work.columns] + ["IMR"],
        fe1_col=fe1_col,
        fe2_col=fe2_col,
        cluster1_col=cluster1_col,
        cluster2_col=cluster2_col,
        bootstrap_col=bootstrap_col,
        n_boot=n_boot,
        seed=seed,
        unit_col=unit_col,
    )
    if not second:
        return None
    return {
        "first_stage_n": len(fs_df),
        "first_stage_pseudo_r2": pseudo_r2,
        "peer_iv_coef": float(opt.x[1]),
        "peer_iv_z": peer_z,
        "second_stage": second,
    }


# Canonical internal column names every causal study needs (Study aliases user columns to these).
CORE_PANEL_COLUMNS: tuple[str, ...] = ("ticker", "year", "jurisdiction", "sector", "Regime")


def validate_panel_schema(
    df: pd.DataFrame,
    required_cols: list[str] | None = None,
    *,
    unit_col: str = "ticker",
    time_col: str | None = "year",
) -> dict:
    """
    Validate required panel columns, non-emptiness, and unique `(unit, time)` keys (or unique
    `unit` keys when `time_col` is None for cross-sectional assessments).
    """
    req = list(required_cols) if required_cols is not None else list(CORE_PANEL_COLUMNS)
    missing = [c for c in req if c not in df.columns]
    if missing:
        raise ValueError(f"Panel schema validation failed; missing columns: {missing}")
    if df.empty:
        raise ValueError("Panel schema validation failed; DataFrame is empty.")
    key_cols = [unit_col] if time_col is None else [unit_col, time_col]
    dups = int(df.duplicated(subset=key_cols).sum())
    if dups > 0:
        key_desc = unit_col if time_col is None else f"({unit_col}, {time_col})"
        raise ValueError(f"Panel schema validation failed; found {dups} duplicate {key_desc} rows.")
    years = sorted(df[time_col].dropna().unique().tolist()) if (time_col and time_col in df.columns) else []
    return {
        "n_rows": len(df),
        "n_firms": int(df[unit_col].nunique()),
        "years": years,
    }


def build_stacked_panel(
    df: pd.DataFrame,
    pre_window: int = 3,
    post_window: int = 2,
    exclude_transitional_controls: bool = False,
    binding_value: int | float = 2,
    transitional_value: int | float | None = 1,
    *,
    unit_col: str = "ticker",
    time_col: str = "year",
    treatment_col: str = "Regime",
    sector_col: str | None = "sector",
) -> pd.DataFrame:
    """
    Construct a cohort-stacked DiD panel (Cengiz et al., 2019) from binding Regime==binding_value
    cohorts against clean not-yet-treated / never-treated (Regime != binding_value in cohort window) controls.

    By default (`exclude_transitional_controls=False`), units in `Regime == transitional_value`
    (a partial or phased-in regime that does not bind the outcome) are retained as controls. Set
    `exclude_transitional_controls=True` to restrict clean controls to non-transitional units
    within the `[c - pre_window, c + post_window]` cohort window.
    """
    # Identify first binding (treatment) year per treated unit
    u, yr, trt = unit_col, time_col, treatment_col
    t2 = df[df[trt] == binding_value].groupby(u)[yr].min()
    cohorts = sorted(t2.unique())
    stacks = []

    for c in cohorts:
        lo, hi = c - pre_window, c + post_window
        sub = df[(df[yr] >= lo) & (df[yr] <= hi)].copy()
        treated_units = set(t2[t2 == c].index)
        # Clean controls: units never reaching treatment == binding_value inside [lo, hi]
        future_or_curr_t2 = set(t2[t2 <= hi].index)
        clean_controls = set(sub[u].unique()) - future_or_curr_t2
        if exclude_transitional_controls and transitional_value is not None:
            trans_units = set(sub[sub[trt] == transitional_value][u].unique())
            clean_controls -= trans_units
        keep = treated_units | clean_controls
        sub = sub[sub[u].isin(keep)].copy()
        if sub.empty:
            continue
        sub["cohort_c"] = int(c)
        sub["Treat"] = sub[u].isin(treated_units).astype(int)
        sub["Post"] = (sub[yr] >= c).astype(int)
        sub["rel_time"] = sub[yr] - int(c)
        sub["unit_cohort"] = sub[u].astype(str) + "_" + str(c)
        if sector_col and sector_col in sub.columns:
            sub["ind_cohort_year"] = sub[sector_col].astype(str) + "_" + str(c) + "_" + sub[yr].astype(str)
        else:
            sub["ind_cohort_year"] = str(c) + "_" + sub[yr].astype(str)
        stacks.append(sub)

    if not stacks:
        return pd.DataFrame()
    return pd.concat(stacks, ignore_index=True)


def demean_twoway_fe(
    arr: np.ndarray,
    g1: np.ndarray,
    g2: np.ndarray,
    weights: np.ndarray | None = None,
    max_iter: int = 40,
    tol: float = 1e-8,
) -> np.ndarray:
    """Iterative alternating projections (Frisch-Waugh-Lovell) for two-way fixed effects."""
    x = arr.astype(float).copy()
    if x.ndim == 1:
        x = x[:, None]
    n_cols = x.shape[1]
    w = np.ones(len(x), dtype=float) if weights is None else np.asarray(weights, dtype=float)

    _, inv1 = np.unique(g1, return_inverse=True)
    _, inv2 = np.unique(g2, return_inverse=True)
    c1 = np.maximum(np.bincount(inv1, weights=w), 1e-12)[:, None]
    c2 = np.maximum(np.bincount(inv2, weights=w), 1e-12)[:, None]

    for _ in range(max_iter):
        prev = x.copy()
        s1 = np.zeros((len(c1), n_cols))
        np.add.at(s1, inv1, x * w[:, None])
        x -= (s1 / c1)[inv1]
        s2 = np.zeros((len(c2), n_cols))
        np.add.at(s2, inv2, x * w[:, None])
        x -= (s2 / c2)[inv2]
        if np.max(np.abs(x - prev)) < tol:
            break
    return x


def _cluster_meat(X: np.ndarray, e: np.ndarray, clusters: np.ndarray) -> np.ndarray:
    _, inv = np.unique(clusters, return_inverse=True)
    n_c = inv.max() + 1
    Xe = X * e[:, None]
    S = np.zeros((n_c, X.shape[1]))
    np.add.at(S, inv, Xe)
    return S.T @ S


def fit_twoway_fe_ols(
    df: pd.DataFrame,
    y_col: str,
    x_cols: list[str],
    fe1_col: str = "unit_cohort",
    fe2_col: str = "ind_cohort_year",
    cluster1_col: str = "jurisdiction",
    cluster2_col: str = "ticker",
    bootstrap_col: str = "jurisdiction",
    weights_col: str | None = None,
    n_boot: int = 999,
    seed: int = 42,
    joint_test_cols: list[str] | None = None,
    *,
    unit_col: str | None = None,
) -> dict | None:
    """
    Estimate two-way FE OLS with Cameron-Gelbach-Miller (2011) two-way clustered SEs
    and Webb (2023) 6-point wild cluster bootstrap p-values.
    """
    req = [y_col] + x_cols + [fe1_col, fe2_col, cluster1_col, cluster2_col]
    if weights_col:
        req.append(weights_col)
    sub = df.dropna(subset=req).copy()
    if len(sub) < 30:
        return None

    w_raw = sub[weights_col].to_numpy(dtype=float) if weights_col else None
    y_raw = sub[y_col].to_numpy(dtype=float)
    X_raw = sub[x_cols].to_numpy(dtype=float)
    g1 = sub[fe1_col].to_numpy()
    g2 = sub[fe2_col].to_numpy()

    Z = demean_twoway_fe(np.column_stack([y_raw, X_raw]), g1, g2, weights=w_raw)
    if w_raw is not None:
        Z = Z * np.sqrt(w_raw)[:, None]
    y = Z[:, 0]
    X = Z[:, 1:]

    # Drop collinear columns after FE absorption: zero-variance columns first, then any column that is
    # a linear combination of earlier kept columns (rank check). Without the rank check, np.linalg.pinv
    # silently splits the coefficient of exactly duplicated regressors across them.
    keep_idx: list[int] = []
    for i in range(X.shape[1]):
        if np.std(X[:, i]) <= 1e-10:
            continue
        cand = X[:, keep_idx + [i]]
        scale = np.linalg.norm(cand, axis=0)
        if np.linalg.matrix_rank(cand / scale, tol=1e-8) == len(keep_idx) + 1:
            keep_idx.append(i)
    dropped = [x_cols[i] for i in range(X.shape[1]) if i not in keep_idx]
    if dropped:
        print(f"[Collinear Dropped | {y_col}] Absorbed by FEs: {dropped}")
    if not keep_idx:
        return None
    X = X[:, keep_idx]
    kept_names = [x_cols[i] for i in keep_idx]

    XtX_inv = np.linalg.pinv(X.T @ X)
    beta = XtX_inv @ (X.T @ y)
    resid = y - X @ beta

    c1 = sub[cluster1_col].to_numpy()
    c2 = sub[cluster2_col].to_numpy()
    c12 = np.array([f"{a}_{b}" for a, b in zip(c1, c2)])

    M1 = _cluster_meat(X, resid, c1)
    M2 = _cluster_meat(X, resid, c2)
    M12 = _cluster_meat(X, resid, c12)
    V = XtX_inv @ (M1 + M2 - M12) @ XtX_inv
    se = np.sqrt(np.maximum(np.diag(V), 1e-16))
    t_stats = beta / se

    # Webb 6-point wild cluster bootstrap under null on each coefficient (using Rademacher/Webb residuals)
    boot_p = np.full(len(beta), np.nan)
    if n_boot > 0:
        rng = np.random.default_rng(seed)
        _, b_inv = np.unique(sub[bootstrap_col].to_numpy(), return_inverse=True)
        n_cl = b_inv.max() + 1
        if n_cl >= 2:
            y_hat = X @ beta
            boot_t = np.zeros((n_boot, len(beta)))
            for b in range(n_boot):
                w = webb_six_point_weights(rng, n_cl)[b_inv]
                yb = y_hat + resid * w
                bb = XtX_inv @ (X.T @ yb)
                eb = yb - X @ bb
                Mb = _cluster_meat(X, eb, sub[bootstrap_col].to_numpy())
                Vb = XtX_inv @ Mb @ XtX_inv
                seb = np.sqrt(np.maximum(np.diag(Vb), 1e-16))
                boot_t[b] = (bb - beta) / seb
            boot_p = np.mean(np.abs(boot_t) >= np.abs(t_stats)[None, :], axis=0)

    p_asym = 2.0 * (1.0 - stats.norm.cdf(np.abs(t_stats)))
    tss = np.sum((y - np.mean(y)) ** 2)
    r2_within = 1.0 - (np.sum(resid ** 2) / tss) if tss > 0 else np.nan

    joint_f = np.nan
    joint_p = np.nan
    joint_df = 0
    if joint_test_cols:
        j_idx = [kept_names.index(c) for c in joint_test_cols if c in kept_names]
        if j_idx:
            b_j = beta[j_idx]
            V_j = V[np.ix_(j_idx, j_idx)]
            joint_df = len(j_idx)
            wald = float(b_j.T @ np.linalg.pinv(V_j) @ b_j)
            joint_f = wald / joint_df
            df_cl = max(int(sub[bootstrap_col].nunique()) - 1, 1)
            joint_p = float(stats.f.sf(joint_f, joint_df, df_cl))

    ucol = (
        unit_col
        if (unit_col and unit_col in sub.columns)
        else ("ticker" if "ticker" in sub.columns else (cluster2_col if cluster2_col in sub.columns else fe1_col))
    )
    return {
        "n_obs": len(sub),
        "n_firms": sub[ucol].nunique(),
        "n_clusters": sub[bootstrap_col].nunique(),
        "r2_within": r2_within,
        "dropped_collinear": dropped,
        "joint_f": joint_f,
        "joint_p": joint_p,
        "joint_df": joint_df,
        "terms": [
            {
                "term": nm,
                "coef": float(b),
                "se_twoway": float(s),
                "t_stat": float(t),
                "p_asym": float(pa),
                "p_wild_webb": float(pw),
            }
            for nm, b, s, t, pa, pw in zip(kept_names, beta, se, t_stats, p_asym, boot_p)
        ],
    }


def restricted_wild_cluster_bootstrap_p(
    df: pd.DataFrame,
    y_col: str,
    x_cols: list[str],
    test_col: str,
    fe1_col: str = "unit_cohort",
    fe2_col: str = "ind_cohort_year",
    cluster_col: str = "jurisdiction",
    n_boot: int = 999,
    seed: int = 42,
) -> dict | None:
    """
    Restricted wild cluster bootstrap (WCR; null H0: beta_test = 0 imposed) with Webb (2023) six-point
    weights and one-way cluster-robust t-statistics, both for the original and the bootstrap draws.
    Recommended over the unrestricted bootstrap when clusters are few or few clusters are treated
    (Cameron, Gelbach & Miller, 2008; MacKinnon & Webb, 2017).
    """
    req = [y_col] + x_cols + [fe1_col, fe2_col, cluster_col]
    sub = df.dropna(subset=req)
    if len(sub) < 30 or test_col not in x_cols:
        return None
    Z = demean_twoway_fe(sub[[y_col] + x_cols].to_numpy(dtype=float), sub[fe1_col].to_numpy(), sub[fe2_col].to_numpy())
    y, X = Z[:, 0], Z[:, 1:]
    keep: list[int] = []
    for i in range(X.shape[1]):
        if np.std(X[:, i]) <= 1e-10:
            continue
        cand = X[:, keep + [i]]
        if np.linalg.matrix_rank(cand / np.linalg.norm(cand, axis=0), tol=1e-8) == len(keep) + 1:
            keep.append(i)
    names = [x_cols[i] for i in keep]
    if test_col not in names:
        return None
    X = X[:, keep]
    j = names.index(test_col)
    clusters = sub[cluster_col].to_numpy()
    _, inv = np.unique(clusters, return_inverse=True)
    n_cl = int(inv.max()) + 1
    if n_cl < 2:
        return None

    XtX_inv = np.linalg.pinv(X.T @ X)
    beta = XtX_inv @ (X.T @ y)
    resid = y - X @ beta
    se_j = np.sqrt(max((XtX_inv @ _cluster_meat(X, resid, clusters) @ XtX_inv)[j, j], 1e-16))
    t_obs = beta[j] / se_j

    X_r = np.delete(X, j, axis=1)
    if X_r.shape[1] > 0:
        beta_r = np.linalg.lstsq(X_r, y, rcond=None)[0]
        y_fit_r = X_r @ beta_r
    else:
        y_fit_r = np.zeros_like(y)
    resid_r = y - y_fit_r

    rng = np.random.default_rng(seed)
    exceed = 0
    for _ in range(n_boot):
        w = webb_six_point_weights(rng, n_cl)[inv]
        yb = y_fit_r + resid_r * w
        bb = XtX_inv @ (X.T @ yb)
        eb = yb - X @ bb
        seb = np.sqrt(max((XtX_inv @ _cluster_meat(X, eb, clusters) @ XtX_inv)[j, j], 1e-16))
        exceed += abs(bb[j] / seb) >= abs(t_obs)
    return {"t_cluster": float(t_obs), "se_cluster": float(se_j), "p_wcr_webb": exceed / n_boot if n_boot > 0 else np.nan, "n_clusters": n_cl}


def entropy_balance_weights(
    df: pd.DataFrame,
    treat_col: str,
    cov_cols: list[str],
    max_iter: int = 200,
) -> pd.Series:
    """
    Hainmueller (2012) entropy balancing: finds non-negative control weights summing to N_treat
    that exactly balance control covariate means to treated covariate means.
    """
    sub = df.dropna(subset=[treat_col] + cov_cols).copy()
    t_mask = sub[treat_col].to_numpy() == 1
    X_t = sub.loc[t_mask, cov_cols].to_numpy(dtype=float)
    X_c = sub.loc[~t_mask, cov_cols].to_numpy(dtype=float)
    if len(X_t) == 0 or len(X_c) == 0:
        return pd.Series(1.0, index=df.index)

    target_mean = X_t.mean(axis=0)
    # Center & scale for numerical stability
    scale = np.where(X_c.std(axis=0) > 1e-8, X_c.std(axis=0), 1.0)
    C = (X_c - target_mean) / scale

    def dual_obj(lam: np.ndarray) -> float:
        return float(np.log(np.mean(np.exp(np.clip(C @ lam, -30, 30)))))

    res = optimize.minimize(dual_obj, np.zeros(C.shape[1]), method="BFGS", options={"maxiter": max_iter})
    raw_w = np.exp(np.clip(C @ res.x, -30, 30))
    ctrl_w = raw_w / np.mean(raw_w)

    weights = pd.Series(1.0, index=df.index)
    weights.loc[sub.index[~t_mask]] = ctrl_w
    return weights


def fit_twoway_fe_iv(
    df: pd.DataFrame,
    y_col: str,
    endog_cols: list[str],
    instr_cols: list[str],
    exog_cols: list[str],
    fe1_col: str = "ticker",
    fe2_col: str = "ind_year",
    cluster1_col: str = "jurisdiction",
    cluster2_col: str = "ticker",
    *,
    unit_col: str | None = None,
) -> dict | None:
    """
    Two-way FE 2SLS estimator with FWL absorption, first-stage F-stat,
    and Cameron-Gelbach-Miller (2011) two-way clustered standard errors.
    """
    req = [y_col] + endog_cols + instr_cols + exog_cols + [fe1_col, fe2_col, cluster1_col, cluster2_col]
    sub = df.dropna(subset=req).copy()
    if len(sub) < 30:
        return None

    cols = [y_col] + endog_cols + instr_cols + exog_cols
    M = demean_twoway_fe(sub[cols].to_numpy(dtype=float), sub[fe1_col].to_numpy(), sub[fe2_col].to_numpy())
    k_e = len(endog_cols)
    k_z = len(instr_cols)

    y = M[:, 0]
    E = M[:, 1 : 1 + k_e]
    Z_excl = M[:, 1 + k_e : 1 + k_e + k_z]
    W = M[:, 1 + k_e + k_z :]

    Z = np.column_stack([Z_excl, W])
    X = np.column_stack([E, W])

    # First stage: E_hat = P_Z E
    ZtZ_inv = np.linalg.pinv(Z.T @ Z)
    Pi = ZtZ_inv @ (Z.T @ E)
    E_hat = Z @ Pi
    X_hat = np.column_stack([E_hat, W])

    # First-stage F-stat on excluded instruments (for first endogenous variable)
    e1_resid = E[:, 0] - E_hat[:, 0]
    W_proj = W @ np.linalg.pinv(W.T @ W) @ W.T if W.shape[1] > 0 else 0.0
    e1_r_resid = E[:, 0] - (W_proj @ E[:, 0] if W.shape[1] > 0 else 0.0)
    rss_r = float(np.sum(e1_r_resid ** 2))
    rss_u = float(np.sum(e1_resid ** 2))
    df_d = max(len(sub) - Z.shape[1], 1)
    first_stage_f = ((rss_r - rss_u) / max(k_z, 1)) / max(rss_u / df_d, 1e-16)

    # Second stage
    XhXh_inv = np.linalg.pinv(X_hat.T @ X_hat)
    beta = XhXh_inv @ (X_hat.T @ y)
    resid = y - X @ beta

    c1 = sub[cluster1_col].to_numpy()
    c2 = sub[cluster2_col].to_numpy()
    c12 = np.array([f"{a}_{b}" for a, b in zip(c1, c2)])
    V = XhXh_inv @ (_cluster_meat(X_hat, resid, c1) + _cluster_meat(X_hat, resid, c2) - _cluster_meat(X_hat, resid, c12)) @ XhXh_inv
    se = np.sqrt(np.maximum(np.diag(V), 1e-16))
    t_stats = beta / se
    p_asym = 2.0 * (1.0 - stats.norm.cdf(np.abs(t_stats)))
    names = endog_cols + exog_cols

    ucol = (
        unit_col
        if (unit_col and unit_col in sub.columns)
        else ("ticker" if "ticker" in sub.columns else (cluster2_col if cluster2_col in sub.columns else fe1_col))
    )
    return {
        "n_obs": len(sub),
        "n_firms": sub[ucol].nunique(),
        "first_stage_f": first_stage_f,
        "terms": [
            {"term": nm, "coef": float(b), "se_twoway": float(s), "t_stat": float(t), "p_asym": float(pa)}
            for nm, b, s, t, pa in zip(names, beta, se, t_stats, p_asym)
        ],
    }


def plot_event_study(
    ev_df: pd.DataFrame,
    out_dir: Path,
    outcome: str,
    filename_stem: str = "fig_event_study",
) -> list[Path]:
    """
    Plot dynamic event-study coefficients with 90% and 95% confidence intervals
    and the joint pre-trend F-test p-value, saving PDF and PNG outputs.
    """
    filename_stem = plain_name(filename_stem)
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("[Plot] matplotlib not installed; skipping event-study figure (install with `.[plot]`).")
        return []

    sub = ev_df.copy()
    if "outcome" in sub.columns:
        sub = sub[sub["outcome"] == outcome].copy()
    sub = sub[sub["term"].astype(str).str.startswith("Treat_x_tau_")].copy()
    if sub.empty:
        return []

    def _parse_tau(t: str) -> int:
        suf = t.replace("Treat_x_tau_", "")
        return -int(suf[1:]) if suf.startswith("m") else int(suf)

    sub["tau"] = sub["term"].astype(str).apply(_parse_tau)
    pts = [
        {"tau": int(r["tau"]), "coef": float(r["coef"]), "se": float(r["se_twoway"])}
        for _, r in sub.iterrows()
    ]
    if not any(p["tau"] == -1 for p in pts):
        pts.append({"tau": -1, "coef": 0.0, "se": 0.0})
    pdf_pts = pd.DataFrame(pts).sort_values("tau")

    pre_p = sub["pretrend_joint_p"].dropna().iloc[0] if "pretrend_joint_p" in sub.columns and sub["pretrend_joint_p"].notna().any() else np.nan
    pre_f = sub["pretrend_joint_f"].dropna().iloc[0] if "pretrend_joint_f" in sub.columns and sub["pretrend_joint_f"].notna().any() else np.nan

    fig, ax = plt.subplots(figsize=(7.5, 4.5))
    taus = pdf_pts["tau"].to_numpy()
    coefs = pdf_pts["coef"].to_numpy()
    ses = pdf_pts["se"].to_numpy()

    ax.axhline(0.0, color="black", linewidth=0.9, linestyle="--")
    ax.axvline(-0.5, color="firebrick", linewidth=1.0, linestyle=":")
    ax.errorbar(taus, coefs, yerr=1.96 * ses, fmt="none", ecolor="#94a3b8", elinewidth=1.4, capsize=3, label="95% CI")
    ax.errorbar(taus, coefs, yerr=1.645 * ses, fmt="none", ecolor="#1e3a8a", elinewidth=2.6, capsize=0, label="90% CI")
    ax.plot(taus, coefs, marker="o", color="#1e3a8a", linewidth=1.6, markersize=6, label="Point Estimate")

    title = f"Dynamic Event Study: {outcome} (Ref. $\\tau = -1$)"
    if np.isfinite(pre_p):
        title += f"\nJoint pre-trend F-test: F = {pre_f:.2f}, p = {pre_p:.3f}"
    ax.set_title(title, fontsize=11)
    ax.set_xlabel("Event time relative to treatment ($\\tau$)", fontsize=10)
    ax.set_ylabel("Estimated Effect", fontsize=10)
    ax.set_xticks(taus)
    ax.legend(frameon=False, fontsize=9)
    ax.grid(axis="y", linestyle=":", alpha=0.4)
    fig.tight_layout()

    out_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for ext in ("pdf", "png"):
        p = out_dir / f"{filename_stem}.{ext}"
        fig.savefig(p, dpi=200)
        saved.append(p)
    plt.close(fig)
    return saved


def _stars(p: float) -> str:
    if pd.isna(p):
        return ""
    if p < 0.01:
        return "***"
    if p < 0.05:
        return "**"
    if p < 0.10:
        return "*"
    return ""


def export_formatted_tables(out_dir: Path, formats: list[str], csv_paths: list[Path] | None = None) -> None:
    """
    Export table CSVs to Markdown (.md) and/or LaTeX (.tex) beside them.

    `csv_paths` lists the CSVs to convert; by default every `*.csv` in `out_dir`.
    """
    want_md = "md" in formats
    want_tex = "tex" in formats
    if not (want_md or want_tex):
        return
    paths = sorted(out_dir.glob("*.csv")) if csv_paths is None else sorted(csv_paths)
    for csv_path in paths:
        try:
            df = pd.read_csv(csv_path)
        except pd.errors.EmptyDataError:
            continue
        if df.empty:
            continue
        if "coef" in df.columns and "p_wild_webb" in df.columns:
            # Stars follow the restricted (null-imposed) wild bootstrap p where a table reports one.
            p_star = df["p_wild_webb"]
            if "p_wcr_webb" in df.columns:
                p_star = df["p_wcr_webb"].where(df["p_wcr_webb"].notna(), df["p_wild_webb"])
            df["coef_fmt"] = [
                f"{c:.4f}{_stars(p)} ({s:.4f})"
                for c, s, p in zip(df["coef"], df["se_twoway"], p_star)
            ]
        stem = csv_path.stem
        if want_md:
            (out_dir / f"{stem}.md").write_text(df.to_markdown(index=False) + "\n", encoding="utf-8")
        if want_tex:
            (out_dir / f"{stem}.tex").write_text(df.to_latex(index=False, float_format="%.4f"), encoding="utf-8")
