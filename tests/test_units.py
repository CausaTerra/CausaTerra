"""Declared units stop a roll-up over mixed units, and convert within one dimension."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import causaterra as ct


def _rows(**columns) -> pd.DataFrame:
    return pd.DataFrame({"firm": ["A", "A", "B", "B"], "year": [2019] * 4, **columns})


def _roll(df: pd.DataFrame, rule: ct.RollupRule, by=("firm", "year")) -> pd.DataFrame:
    return ct.rollup_panel(df, group_cols=list(by), rules=[rule])[0]


SUM = ct.RollupRule(out_col="total", agg="sum", value_col="v")
MEAN = ct.RollupRule(out_col="mean", agg="weighted_mean", value_col="v", weight_col="w")
RATIO = ct.RollupRule(out_col="ratio", agg="ratio_of_sums", numerator_col="n", denominator_col="d")


@pytest.mark.parametrize(
    "rule,column",
    [(SUM, "v"), (MEAN, "v"), (MEAN, "w"), (RATIO, "n"), (RATIO, "d")],
    ids=["sum-value", "mean-value", "mean-weight", "numerator", "denominator"],
)
@pytest.mark.parametrize("second", ["ktCO2e", None, "  "], ids=["two-units", "missing", "blank"])
def test_a_group_with_mixed_or_missing_units_raises(rule, column, second):
    df = _rows(v=[1.0] * 4, w=[1.0] * 4, n=[1.0] * 4, d=[1.0] * 4)
    df[f"{column}_unit"] = ["tCO2e", second, "tCO2e", "tCO2e"]
    with pytest.raises(ct.UnitError) as error:
        _roll(df, rule)
    message = str(error.value)
    assert f"'{column}'" in message and "firm='A'" in message and "year=2019" in message
    if second == "ktCO2e":
        assert "ktCO2e" in message and "tCO2e" in message


def test_rows_that_do_not_contribute_need_no_unit():
    df = _rows(v=[1.0, np.nan, 2.0, 3.0], v_unit=["t", None, "t", "t"], w=[1.0, 1.0, 1.0, 0.0],
               w_unit=["EUR", None, "EUR", "USD"])
    total = ct.RollupRule(out_col="total", agg="sum", value_col="v", min_coverage=0.5)
    mean = ct.RollupRule(out_col="mean", agg="weighted_mean", value_col="v", weight_col="w", min_coverage=0.5)
    assert _roll(df, total).total.tolist() == [1.0, 5.0]
    assert _roll(df, mean)["mean"].tolist() == [1.0, 2.0]


def test_units_are_compared_after_trimming_and_columns_may_differ_from_each_other():
    df = _rows(v=[1.0] * 4, v_unit=[" tCO2e", "tCO2e ", "tCO2e", "tCO2e"], w=[1.0] * 4, w_unit=["EUR"] * 4)
    out = _roll(df, MEAN)
    assert out.columns.tolist() == ["firm", "year", "mean", "mean_unit"]
    assert out.mean_unit.tolist() == ["tCO2e", "tCO2e"]


def test_different_currencies_per_group_pass_and_a_later_roll_up_across_them_raises():
    df = _rows(v=[1.0, 2.0, 3.0, 4.0], v_unit=["EUR", "EUR", "USD", "USD"])
    out = _roll(df, SUM)
    assert out.total_unit.tolist() == ["EUR", "USD"]
    again = ct.RollupRule(out_col="all", agg="sum", value_col="total")
    with pytest.raises(ct.UnitError, match="total"):
        _roll(out, again, by=("year",))
    assert _roll(out, again, by=("firm",))["all_unit"].tolist() == ["EUR", "USD"]


@pytest.mark.parametrize(
    "declared,expected",
    [({"n": "EUR"}, "EUR/?"), ({"d": "MWh"}, "?/MWh"), ({"n": "tCO2e", "d": "MWh"}, "tCO2e/MWh")],
)
def test_a_ratio_keeps_the_units_it_was_given(declared, expected):
    df = _rows(n=[1.0] * 4, d=[2.0] * 4)
    for column, unit in declared.items():
        df[f"{column}_unit"] = unit
    assert _roll(df, RATIO).ratio_unit.tolist() == [expected, expected]


def test_ratios_in_different_currencies_cannot_be_averaged():
    df = _rows(n=[1.0] * 4, d=[2.0] * 4, n_unit=["EUR", "EUR", "USD", "USD"])
    out = _roll(df, RATIO).assign(w=1.0)
    rule = ct.RollupRule(out_col="average", agg="weighted_mean", value_col="ratio", weight_col="w")
    with pytest.raises(ct.UnitError, match="ratio"):
        _roll(out, rule, by=("year",))


def test_unit_cols_names_the_unit_column_and_wins_over_the_default():
    df = _rows(v=[1.0] * 4, v_unit=["a", "b", "c", "d"], currency=["EUR", "EUR", "USD", "USD"])
    rule = ct.RollupRule(out_col="total", agg="sum", value_col="v", unit_cols={"v": "currency"})
    assert _roll(df, rule).total_unit.tolist() == ["EUR", "USD"]
    with pytest.raises(ct.UnitError, match="currency"):
        _roll(df.drop(columns="currency"), rule)
    with pytest.raises(ValueError, match="other"):
        ct.RollupRule(out_col="total", agg="sum", value_col="v", unit_cols={"other": "currency"})


def test_a_weight_unit_alone_adds_no_output_column_and_nothing_declared_changes_nothing():
    df = _rows(v=[1.0] * 4, w=[1.0] * 4, w_unit=["EUR"] * 4)
    assert _roll(df, MEAN).columns.tolist() == ["firm", "year", "mean"]
    assert _roll(df, SUM).columns.tolist() == ["firm", "year", "total"]


def test_an_empty_input_keeps_the_unit_column():
    df = _rows(v=[1.0] * 4, v_unit=["t"] * 4).iloc[:0]
    assert _roll(df, SUM).columns.tolist() == ["firm", "year", "total", "total_unit"]


@pytest.mark.parametrize(
    "unit,to,factor",
    [("ktCO2e", "tCO2e", 1e3), ("tCO2e", "kgCO2e", 1e3), ("kgCO2e", "ktCO2e", 1e-6), ("MWh", "GJ", 3.6),
     ("TJ", "GJ", 1e3), ("MWh", "kWh", 1e3), ("GJ", "MWh", 1 / 3.6), ("tCO2e", "tCO2e", 1.0)],
)
def test_convert_units(unit, to, factor):
    df = pd.DataFrame({"e": [2.0, np.nan], "e_unit": [f" {unit} ", "anything"]})
    out = ct.convert_units(df, "e", to)
    assert out.e[0] == pytest.approx(2.0 * factor, rel=1e-12) and np.isnan(out.e[1])
    assert out.e_unit.tolist() == [to, "anything"]
    assert df.e[0] == 2.0 and df.e_unit[0] == f" {unit} "


@pytest.mark.parametrize(
    "columns,to",
    [
        ({"e": [1.0]}, "tCO2e"),
        ({"e": [1.0], "e_unit": [None]}, "tCO2e"),
        ({"e": [1.0], "e_unit": ["t"]}, "tCO2e"),
        ({"e": [1.0], "e_unit": ["tCO2e"]}, "tonnes"),
        ({"e": [1.0], "e_unit": ["tCO2e"]}, "MWh"),
        ({"e": [1.0], "e_unit": ["GJ"]}, "kgCO2e"),
    ],
    ids=["no-column", "no-unit", "unlisted-from", "unlisted-to", "mass-to-energy", "energy-to-mass"],
)
def test_convert_units_refuses(columns, to):
    with pytest.raises(ct.UnitError):
        ct.convert_units(pd.DataFrame(columns), "e", to)


def test_convert_units_accepts_categorical_units_and_integer_values():
    df = pd.DataFrame({"e": pd.array([1, None], dtype="Int64"), "e_unit": pd.Categorical(["TJ", None])})
    out = ct.convert_units(df, "e", "GJ")
    assert out.e[0] == 1000.0 and out.e_unit[0] == "GJ" and pd.isna(out.e_unit[1])


def test_categorical_keys_keep_each_unit_on_its_own_row(monkeypatch):
    """pandas 2 lists every combination of categorical keys unless told otherwise."""
    original = pd.DataFrame.groupby

    def observed_false(self, *args, **kwargs):
        kwargs.setdefault("observed", False)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "groupby", observed_false)
    df = pd.DataFrame(
        {
            "firm": pd.Categorical(["a", "b"]),
            "year": pd.Categorical([2021, 2020]),
            "v": [1.0, 4.0],
            "v_unit": ["EUR", "USD"],
        }
    )
    out = _roll(df, SUM)
    rows = [tuple(row) for row in out[["firm", "year", "total", "total_unit"]].itertuples(index=False)]
    assert rows == [("a", 2021, 1.0, "EUR"), ("b", 2020, 4.0, "USD")]
