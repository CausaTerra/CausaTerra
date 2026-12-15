"""Carbon-accounting data sources: staged inputs, parsers and derived reference tables."""

from __future__ import annotations

import io
import zipfile

import numpy as np
import pandas as pd
import pytest

from causaterra.packs.carbon_accounting.sources import benchmarks, esrs_ixbrl, eu_osf, report_pdfs
from causaterra.warehouse import DataHome, SourceUnavailable, get_source, ingest


def test_sources_are_registered_in_dependency_order():
    from causaterra.warehouse import build_order

    order = build_order(["eu_emission_reports_benchmark", "open_lca_physical_factors"])
    assert order.index("eu_osf") < order.index("eu_osf_clean") < order.index("eu_emission_reports_benchmark")
    assert order.index("uk_desnz_factors") < order.index("open_lca_physical_factors")
    for name in ("useeio_factors", "ipcc_efdb", "exiobase_leontief_benchmarks", "esrs_ixbrl", "report_pdfs"):
        assert get_source(name).name == name


def test_staged_source_reports_missing_reference_files(tmp_path):
    home = DataHome(tmp_path)
    status = ingest(home, ["ipcc_efdb"])
    assert status["ipcc_efdb"].startswith("unavailable") and "EFDB_output.xlsx" in status["ipcc_efdb"]


def test_ipcc_efdb_strips_text_and_records_catalog(tmp_path):
    home = DataHome(tmp_path)
    pd.DataFrame({"Gas": ["  CO2 ", "CH4"], "Value": [1.5, 2.0]}).to_excel(
        home.reference / "EFDB_output.xlsx", sheet_name="Sheet1", index=False
    )
    assert ingest(home, ["ipcc_efdb"])["ipcc_efdb"] == "ok"
    out = pd.read_csv(home.processed / "ipcc_efdb_factors.csv")
    assert out["Gas"].tolist() == ["CO2", "CH4"]
    assert "processed/ipcc_efdb_factors.csv" in home.catalog()["ipcc_efdb"]["build"]["files"]


def test_scale_jump_flags():
    df = pd.DataFrame({"ticker": ["A"] * 4 + ["B"] * 2, "x": [10.0, 11.0, 12.0, 2000.0, 0.0, 0.0]})
    assert eu_osf.flag_scale_jumps(df, "x").tolist() == [False, False, False, True, False, False]


def test_company_name_normalisation():
    assert eu_osf.norm_company_name("Société Générale SA") == "societegenerale"
    assert eu_osf.norm_company_name("Siemens AG") == "siemens"


def test_leontief_benchmarks(tmp_path):
    home = DataHome(tmp_path)
    pd.DataFrame(
        {"region": ["GB", "GB", "JP"], "sector": ["Manufacture of cement", "Manufacture of steel", "Banking"],
         "theta1_ghg": [0.5, 0.25, 0.5], "total_ghg_kgco2e_per_eur": [1.0, 2.0, 0.1]}
    ).to_csv(home.reference / "exiobase_2024_leontief_theta1.csv", index=False)
    pd.DataFrame(
        {"region": ["GB", "GB", "JP"], "sector": ["Manufacture of cement", "Manufacture of steel", "Banking"],
         "energy_mj_per_eur": [3.6, 7.2, 0.0]}
    ).to_csv(home.reference / "exiobase_2024_9800_sectors_lcsa.csv", index=False)
    assert ingest(home, ["exiobase_leontief_benchmarks"])["exiobase_leontief_benchmarks"] == "ok"
    out = pd.read_csv(home.processed / "exiobase_2024_leontief_benchmarks.csv")
    uk = out[(out["jurisdiction"] == "United Kingdom") & (out["sector_group"] == "Basic Materials")].iloc[0]
    assert uk["leontief_upstream_mult_2024"] == pytest.approx(2.0)  # median of (1-.5)/.5 = 1 and (1-.25)/.25 = 3
    assert uk["leontief_tco2e_per_mwh_2024"] == pytest.approx(1.0)
    assert uk["n_exiobase_cells"] == 2
    jp = out[(out["jurisdiction"] == "Japan") & (out["sector_group"] == "Financials")].iloc[0]
    assert np.isnan(jp["leontief_tco2e_per_mwh_2024"])  # zero energy intensity


def test_climate_trace_build_reads_cached_responses(tmp_path):
    home = DataHome(tmp_path)
    src = get_source("climate_trace_baselines")
    (home.raw(src.name) / "GBR_2022_2024.json").write_text(
        '[{"year": 2023, "emissions": {"co2e_100yr": 5.0, "co2": 4.0, "ch4": 0.1}}]', encoding="utf-8"
    )
    src.build(home)
    out = pd.read_csv(home.processed / "climatetrace_jurisdiction_baselines.csv")
    assert out.to_dict("records") == [
        {"jurisdiction": "United Kingdom", "iso3": "GBR", "year": 2023, "co2e_100yr": 5.0, "co2": 4.0, "ch4": 0.1}
    ]


_REPORT = """<html><body>
<p>Limited assurance (ISAE 3000) by KPMG on the sustainability statement.</p>
<ix:nonFraction name="esrs:GrossScope3GHGEmissions" unitRef="tCO2e">1,234</ix:nonFraction>
<table>
<tr><td>Indicator (ktCO2e)</td><td>2024</td><td>2023</td></tr>
<tr><td>Gross Scope 1 GHG emissions</td><td>1,5</td><td>2</td></tr>
<tr><td>Total Scope 3</td><td>40</td><td>45</td></tr>
<tr><td>Category 4 - upstream transport</td><td>7</td><td>n/a</td></tr>
<tr><td>Share of scope 3 from primary data</td><td>35 %</td><td></td></tr>
</table></body></html>"""


def test_esrs_document_scan():
    rows = pd.DataFrame(esrs_ixbrl.scan_esrs_document(_REPORT.encode(), "X.PA", "2024-12-31", "doc"))
    got = {(r.concept, r.period_end): r.value for r in rows.itertuples()}
    assert got[("esrs:AssuranceLimited", "2024-12-31")] == 1
    assert got[("esrs:AssuranceBig4", "2024-12-31")] == 1
    assert ("esrs:AssuranceReasonable", "2024-12-31") not in got
    assert got[("esrs:GrossScope3GHGEmissions", "2024-12-31")] == 40_000.0  # table unit applies to every row
    assert got[("esrs:GrossScope1GHGEmissions", "2024-12-31")] == 1500.0  # French decimal comma, kt
    assert got[("esrs:Scope3Category4GHGEmissions", "2024-12-31")] == 7_000.0
    assert not any(k[1] == "2023-12-31" for k in got)  # only 2024-2026 columns are read
    tagged = rows[(rows["concept"] == "esrs:GrossScope3GHGEmissions") & (rows["unit"] == "tCO2e")]["value"].tolist()
    assert "1234" in tagged  # the iXBRL fact, alongside the table row
    assert got[("esrs:PercentageOfScope3GHGEmissionsCalculatedUsingPrimaryData", "2024-12-31")] == 35.0


def test_esrs_document_without_assurance_statement_yields_nothing():
    assert esrs_ixbrl.scan_esrs_document(b"<table><tr><td>Total Scope 3</td><td>2024</td></tr></table>", "X", "", "d") == []


def test_esrs_build_scans_zip_packages(tmp_path):
    home = DataHome(tmp_path)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("report/x.xhtml", _REPORT)
        zf.writestr("report/readme.txt", "ignored")
    (home.raw("esrs_ixbrl") / "X.PA_2024.zip").write_bytes(buf.getvalue())
    src = get_source("esrs_ixbrl")
    src.workers = 1
    src.build(home)
    out = pd.read_csv(home.processed / "eu_esrs_ixbrl_extracted.csv")
    assert set(out["ticker"]) == {"X.PA"} and out["fxo_id"].str.startswith("X.PA_2024.zip:report/x.xhtml").all()


@pytest.mark.parametrize(
    "text, pct, expected",
    [
        ("Spend-based method", None, (1.0, 1.0, 1.0)),
        ("Hybrid method", 40.0, (0.3, 0.0, 0.6)),
        ("Supplier-specific method", None, (0.0, 0.0, 0.0)),
        ("Average data method", None, (0.0, 0.0, 0.0)),
    ],
)
def test_spend_share_classification(text, pct, expected):
    assert report_pdfs.classify_spend_share(text, pct) == pytest.approx(expected)
    assert all(np.isnan(report_pdfs.classify_spend_share("not stated", None)))


def test_scope3_category_matching():
    assert report_pdfs.match_scope3_category("C6.5 Purchased goods and services") == (1, "Purchased goods and services")
    assert report_pdfs.match_scope3_category("Fuel and energy related")[0] == 3
    assert report_pdfs.match_scope3_category("Scope 2") is None


def test_report_summary_weights_and_attrition():
    def row(year, cat, t, base, pdf):
        return {"ticker": "A", "year": year, "pdf_file": pdf, "cat_num": cat, "tco2e": t,
                "SpendShare_base": base, "SpendShare_lb": base, "SpendShare_ub": base, "Assur_Limited": 1}

    rows = pd.DataFrame(
        [row(2023, 1, 100.0, 1.0, "a"), row(2023, 4, 100.0, 0.0, "a"),
         row(2024, 1, 300.0, 1.0, "b"), row(2024, -1, 50.0, np.nan, "b")]
    )
    s = report_pdfs.summarize_report_rows(rows).set_index("year")
    assert s.loc[2023, "S3_disclosed_cat_sum"] == 200.0 and s.loc[2023, "SpendShare_base"] == 0.5
    assert s.loc[2024, "S1_disclosed"] == 50.0
    assert s.loc[2024, "pdf_car"] == 0.5  # category 4 dropped out of {1, 4}
    assert np.isnan(s.loc[2023, "pdf_car"])


def test_report_pdfs_unavailable_without_files(tmp_path):
    with pytest.raises(SourceUnavailable):
        get_source("report_pdfs").build(DataHome(tmp_path))


def test_desnz_summary_scales_after_averaging(tmp_path):
    home = DataHome(tmp_path)
    pd.DataFrame(
        {"Level 1": ["Waste disposal", "Waste disposal"], "UOM": ["tonnes", "tonnes"],
         "GHG Conversion Factor 2026": [100.0, 300.0]}
    ).to_csv(home.processed / "uk_desnz_2026_factors.csv", index=False)
    rows = benchmarks.OpenLCAPhysicalFactors().desnz(home)
    assert rows.to_dict("records") == [
        {"scope3_cat": 5, "activity_group": "Waste disposal", "physical_unit": "tonnes",
         "mean_tco2e_per_unit": 0.2, "median_tco2e_per_unit": 0.2, "n_factors": 2, "source": "UK_DESNZ_2026"}
    ]
