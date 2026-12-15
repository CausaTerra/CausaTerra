"""
Carbon-accounting panel derivations: regime coding, ex-ante exposure split, physical Scope 3
benchmark, assurance flags and category attrition.

`tests/golden/carbon_accounting_derivations/expected_*.csv` were produced by the reference
implementation on the synthetic inputs in the same folder (missing sectors, a zero-asset
firm, late entrants with no base years, loose assurance text, report-parsed overrides,
unmatched and partly missing multipliers). The ported functions must reproduce them exactly.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from causaterra.core import RegimeRule, code_regime
from causaterra.packs.carbon_accounting import (
    assurance_indicators,
    category_attrition_rate,
    ex_ante_intensity_split,
    mean_conversion_factor,
    physical_scope3_benchmark,
)

FIX = Path(__file__).resolve().parent / "golden" / "carbon_accounting_derivations"
KEYS = ["ticker", "year"]

RULES = [
    {"jurisdiction": "European Union", "cohort_contains": "2024", "start": 2024, "regime": 2},
    *[{"jurisdiction": j, "cohort_contains": "2026", "start": 2026, "regime": 2}
      for j in ["Singapore", "Hong Kong", "Australia", "United Kingdom"]],
    {"jurisdiction": "United Kingdom", "cohort_contains": "2026", "start": 2022, "end": 2025, "regime": 1},
    *[{"jurisdiction": j, "cohort_contains": "2026", "start": 2025, "end": 2025, "regime": 1}
      for j in ["Singapore", "Hong Kong", "Australia"]],
    {"jurisdiction": "Malaysia", "start": 2025, "end": 2026, "regime": 1},
]
MULTIPLIER_COLS = ("jurisdiction", "sector_group", "leontief_upstream_mult_2024", "leontief_tco2e_per_mwh_2024")


@pytest.fixture(scope="module")
def derived() -> pd.DataFrame:
    """Apply the derivations in the order a study's panel build uses them."""
    p = pd.read_csv(FIX / "input_panel.csv")
    p["Regime"] = code_regime(p, RULES)
    p = ex_ante_intensity_split(p, base_years=[2018, 2019])
    # Study-side step between the split and the benchmark: carry Scope 1 forward up to two years.
    p = p.sort_values(KEYS).reset_index(drop=True)
    p["S1_tco2e"] = p["S1_tco2e"].fillna(p.groupby("ticker")["S1_tco2e"].ffill(limit=2))
    p["S3_disclosed_matched"] = p["total_s3_emissions_ghg"]
    p = physical_scope3_benchmark(
        p,
        multipliers=pd.read_csv(FIX / "input_multipliers.csv"),
        multiplier_cols=MULTIPLIER_COLS,
        multiplier_label="exiobase_2024_leontief",
        energy_factor=mean_conversion_factor(pd.read_csv(FIX / "input_factors.csv")),
    )
    flags = ["Assur_Reasonable", "Assur_Limited", "Assur_Big4", "Assur_Engineering"]
    also = {f: [f"pdf_{f.lower()}", f"xbrl_{f.lower()}"] for f in flags}
    return assurance_indicators(p, also_from=also)


@pytest.fixture(scope="module")
def expected() -> pd.DataFrame:
    return pd.read_csv(FIX / "expected_panel.csv")


@pytest.mark.parametrize(
    "col",
    ["Regime", "HighPhysCarbon_ex_ante", "S1_tco2e", "S3_physical_matched", "s3_physical_basis",
     "Assur_Reasonable", "Assur_Limited", "Assur_Big4", "Assur_Engineering"],
)
def test_derivations_reproduce_reference(derived, expected, col):
    m = expected[KEYS + [col]].merge(derived[KEYS + [col]], on=KEYS, suffixes=("_ref", "_ct"), validate="1:1")
    assert len(m) == len(expected) == len(derived)
    ref, got = m[f"{col}_ref"], m[f"{col}_ct"]
    if pd.api.types.is_numeric_dtype(ref):
        np.testing.assert_allclose(got.to_numpy(float), ref.to_numpy(float), rtol=1e-12, atol=0, equal_nan=True)
    else:
        assert got.fillna("<NA>").astype(str).tolist() == ref.fillna("<NA>").astype(str).tolist()


def test_category_attrition_rate_reproduces_reference():
    got = category_attrition_rate(pd.read_csv(FIX / "input_categories.csv"))
    ref = pd.read_csv(FIX / "expected_car.csv")
    m = ref.merge(got, on=["ticker", "reporting_year"], how="outer", suffixes=("_ref", "_ct"), indicator=True)
    assert (m["_merge"] == "both").all()
    np.testing.assert_allclose(m["CAR_ct"], m["CAR_ref"], rtol=1e-12, atol=0)


def test_category_attrition_rate_definition():
    cats = pd.DataFrame(
        {
            "firm": ["a"] * 7 + ["b"] * 2,
            "fy": [2020, 2020, 2020, 2021, 2021, 2022, 2022, 2020, 2022],
            "cat": [1, 2, 3, 1, 4, 1, 4, 1, 1],
            "v": [5.0, 1.0, 2.0, 3.0, 1.0, 0.0, np.nan, 1.0, 1.0],
        }
    )
    car = category_attrition_rate(cats, unit_col="firm", time_col="fy", category_col="cat", value_col="v")
    # a: 2021 dropped 2 of {1,2,3}; 2022 has no active category, so no CAR. b: no consecutive years.
    assert car.to_dict("records") == [{"firm": "a", "fy": 2021, "CAR": 2 / 3}]
    assert list(category_attrition_rate(cats.iloc[:0]).columns) == ["ticker", "reporting_year", "CAR"]


def test_code_regime_rules_and_validation():
    panel = pd.DataFrame(
        {"jurisdiction": ["X", "X", "X", "Y"], "cohort_role": ["c2026", "other", np.nan, None], "year": [2025, 2026, 2026, 2026]}
    )
    rules = pd.DataFrame(
        [
            {"jurisdiction": "X", "cohort_contains": "2026", "start": 2026, "end": None, "regime": 2},
            {"jurisdiction": "X", "cohort_contains": "2026", "start": 2024, "end": 2025, "regime": 1},
            {"jurisdiction": "Y", "cohort_contains": "", "start": 2026, "end": np.nan, "regime": 1},
        ]
    )
    assert code_regime(panel, rules).tolist() == [1, 0, 0, 1]
    assert code_regime(panel, [RegimeRule("X", 2, 2026)]).tolist() == [0, 2, 2, 0]
    with pytest.raises(ValueError, match="Unknown regime rule keys"):
        code_regime(panel, [{"jurisdiction": "X", "regime": 1, "start": 2020, "from": 2020}])
    with pytest.raises(KeyError, match="cohort"):
        code_regime(panel.drop(columns="cohort_role"), [{"jurisdiction": "X", "regime": 1, "start": 2020, "cohort_contains": "c"}])


def test_ex_ante_split_definition():
    p = pd.DataFrame(
        {
            "ticker": ["a", "a", "b", "b", "c", "c", "d", "e"],
            "year": [2018, 2019, 2018, 2019, 2018, 2019, 2021, 2018],
            "S1_tco2e": [10.0, 30.0, 1.0, np.nan, 50.0, 50.0, 9.0, 5.0],
            "S2_lb_tco2e": [0.0, 0.0, 1.0, 2.0, np.nan, np.nan, 9.0, 5.0],
            "totalAssets": [10.0, 99.0, 1.0, 1.0, 100.0, 1.0, 1.0, 0.0],
        }
    )
    out = ex_ante_intensity_split(p, base_years=[2018, 2019], intensity_col="intensity")
    by_firm = out.groupby("ticker")[["HighPhysCarbon_ex_ante", "intensity"]].first()
    # a: 20/10 = 2.0; b: 2/1 = 2.0; c: 50/100 = 0.5; e: zero assets -> undefined -> 0; d: no base years -> NaN.
    assert by_firm.loc[["a", "b", "c"], "intensity"].tolist() == [2.0, 2.0, 0.5]
    assert by_firm["HighPhysCarbon_ex_ante"].fillna(-1).tolist() == [0, 0, 0, -1, 0]  # median 2.0; none strictly above
    out2 = ex_ante_intensity_split(p, base_years=[2018], denominator=pd.Series({"a": 1.0, "b": 100.0, "c": 1.0}))
    assert out2.groupby("ticker")["HighPhysCarbon_ex_ante"].first().loc[["a", "b", "c"]].tolist() == [0, 0, 1]


def test_physical_benchmark_rules():
    p = pd.DataFrame(
        {
            "jurisdiction": ["J", "J", "J", "K", "K"],
            "sector": ["Steel products", "Steel products", "Retail", "Retail", "Retail"],
            "S1_tco2e": [10.0, 10.0, 2.0, 4.0, np.nan],
            "S3_disclosed_matched": [np.nan, np.nan, 20.0, 12.0, 1.0],
            "SpendShare_base": [np.nan, np.nan, 0.0, 0.0, 0.0],
            "energy_total_mwh": [100.0, np.nan, np.nan, 50.0, 50.0],
            "ember_tco2e_per_mwh": [np.nan, np.nan, np.nan, 0.3, np.nan],
        }
    )
    mult = pd.DataFrame({"j": ["J"], "g": ["Basic steel"], "m": [7.0], "e": [np.nan]})
    out = physical_scope3_benchmark(p, multipliers=mult, multiplier_cols=("j", "g", "m", "e"), energy_factor=0.05)
    # Row 0: table multiplier 7, no table energy factor, no grid factor -> 100*0.05 + 10*7.
    # Row 1: no energy -> 10*7. Row 2: sector median S3/S1 of Retail = median(10, 3) = 6.5 -> 2*6.5.
    # Row 3: grid factor 0.3 -> 50*0.3 + 4*6.5. Row 4: no Scope 1 -> NaN.
    np.testing.assert_allclose(out["S3_physical_matched"].to_numpy(), [75.0, 70.0, 13.0, 41.0, np.nan])
    assert out["s3_physical_basis"].fillna("<none>").tolist() == [
        "direct_mwh_plus_io_multiplier", "io_multiplier", "sector_physical_s3_s1",
        "direct_mwh_plus_sector_physical_s3_s1", "<none>",
    ]
    exact = physical_scope3_benchmark(p, multipliers=mult, multiplier_cols=("j", "g", "m", "e"), sector_matching="exact")
    assert exact["s3_physical_basis"].iloc[1] == "sector_physical_s3_s1"
    with pytest.raises(ValueError, match="sector_matching"):
        physical_scope3_benchmark(p, multipliers=mult, multiplier_cols=("j", "g", "m", "e"), sector_matching="fuzzy")


def test_mean_conversion_factor():
    f = pd.read_csv(FIX / "input_factors.csv")
    assert mean_conversion_factor(f) == pytest.approx((0.0461 + 0.0187) / 2)
    assert mean_conversion_factor(f, pattern="no such row") == 0.045


def test_assurance_word_matching_avoids_false_positives():
    p = pd.DataFrame(
        {
            "assur_level": ["Reasonable", "limited assurance", "highlights only", "n/a"],
            "assur_provider": ["Ernst & Young LLP", "Key Survey Partners", "Germany Certifiers", "TÜV SÜD"],
        }
    )
    loose = assurance_indicators(p)
    word = assurance_indicators(p, match="word")
    assert loose["Assur_Big4"].tolist() == [1, 1, 0, 0]  # "key" contains "ey"
    assert word["Assur_Big4"].tolist() == [1, 0, 0, 0]
    assert loose["Assur_Engineering"].tolist() == [0, 0, 1, 0]  # "germany" contains "erm"
    assert word["Assur_Engineering"].tolist() == [0, 0, 0, 1]
    assert loose["Assur_Reasonable"].tolist() == [1, 0, 1, 0]  # "highlights" contains "high"
    assert word["Assur_Reasonable"].tolist() == [1, 0, 0, 0]
    with pytest.raises(ValueError, match="match"):
        assurance_indicators(p, match="fuzzy")
    with pytest.raises(ValueError, match="Unknown assurance flags"):
        assurance_indicators(p, patterns={"Assur_Other": "x"})
