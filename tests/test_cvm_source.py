"""`br_cvm_financials`: CVM consolidated statements from local files. Offline."""

from __future__ import annotations

import pandas as pd

from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse.cvm import USECOLS

AAA, BANK = "11.111.111/0001-11", "22.222.222/0001-22"


def row(cnpj, year, code, label, value, *, version=1, scale="MIL", name=None, order="ÚLTIMO"):
    name = name or ("AMBEV S.A." if cnpj == AAA else "BANCO TESTE S.A.")
    return dict(zip(USECOLS, [cnpj, "1023" if cnpj == BANK else "23264", f"{year}-12-31", f"{year}-12-31", name, version, "REAL", scale, order, code, label, value], strict=True))


def write(home):
    folder = home.raw("br_cvm_financials")
    bpa = [row(AAA, 2023, "1", "Ativo Total", 100), row(AAA, 2023, "1", "Ativo Total", 140, version=2), row(AAA, 2023, "1", "Ativo Total", 140, version=2),
           row(BANK, 2023, "1", "Ativo Total", 900, scale="UNIDADE"), row(AAA, 2022, "1", "Ativo Total", 90), row(AAA, 2022, "1", "Ativo Total", 91),
           row(AAA, 2023, "1", "Ativo Total", 1, version=2, order="PENÚLTIMO")]
    bpp = [row(AAA, 2023, "2.01.04", "Empréstimos e Financiamentos", 10), row(AAA, 2023, "2.02.01", "Empréstimos e Financiamentos", 20),
           row(AAA, 2023, "2.03", "Patrimônio Líquido Consolidado", 50), row(BANK, 2023, "2.02.01", "Depósitos", 700),
           row(BANK, 2023, "2.08", "Patrimônio Líquido Consolidado", 80)]
    dre = [row(AAA, 2023, "3.01", "Receita de Venda de Bens e/ou Serviços", 70), row(AAA, 2023, "3.09", "Resultado Líquido das Operações Continuadas", 8),
           row(AAA, 2023, "3.11", "Lucro/Prejuízo Consolidado do Período", 9)]
    for name, rows in (("bpa", bpa), ("bpp", bpp), ("dre", dre)):
        pd.DataFrame(rows).to_csv(folder / f"{name}_con.csv", index=False, encoding="utf-8")


def build(home, universe=None):
    assert ingest(home, ["br_cvm_financials"], universe=universe)["br_cvm_financials"] == "ok"
    return (pd.read_parquet(home.processed / "br_cvm_firm_years.parquet"), pd.read_parquet(home.processed / "br_cvm_crosswalk.parquet"))


def test_latest_version_scale_debt_and_conflicts(tmp_path):
    home = DataHome(tmp_path)
    write(home)
    out, cross = build(home)
    assert cross.empty
    t = out.set_index(["cnpj", "fiscal_year"])
    a = t.loc[("11111111000111", 2023)]
    assert (a.total_assets, a.total_debt, a.equity, a.revenue, a.net_income) == (140_000, 30_000, 50_000, 70_000, 9_000)
    bank = t.loc[("22222222000122", 2023)]
    assert bank.total_assets == 900 and bank.equity == 80_000 and pd.isna(bank.total_debt) and pd.isna(bank.revenue)
    assert ("11111111000111", 2022) not in t.index or pd.isna(t.loc[("11111111000111", 2022)].total_assets)  # two different values


def test_universe_links_by_code_or_exact_name_only(tmp_path):
    home = DataHome(tmp_path)
    write(home)
    uni = pd.DataFrame({"ticker": ["ABEV3.SA", "BANK3.SA", "NEAR3.SA", "AMBEV.US", "X"],
                        "company_hint": ["Ambev", "Some other name", "Ambe", "Ambev", None],
                        "cd_cvm": [None, "001023", None, None, None],
                        "cnpj": [None, None, None, None, "11.111.111/0001-11"]})
    out, cross = build(home, uni)
    assert cross.set_index("firm_id").match.to_dict() == {"ABEV3.SA": "name_exact", "BANK3.SA": "cd_cvm", "NEAR3.SA": "unmatched", "X": "cnpj"}
    assert set(out.firm_id) == {"ABEV3.SA", "BANK3.SA", "X"}


def test_tickers_link_from_registration_tables_before_names(tmp_path):
    home = DataHome(tmp_path)
    write(home)
    fca = home.raw("br_cvm_financials") / "mirror" / "fca"
    fca.mkdir(parents=True)
    pd.DataFrame({"codigo_negociacao": ["ABEV3 ", "TWO3", "TWO3", "GONE3", None],
                  "cnpj_companhia": [BANK, AAA, BANK, "33.333.333/0001-33", AAA]}).to_parquet(fca / "valor_mobiliario__year.2025__part-0.parquet")
    uni = pd.DataFrame({"ticker": ["ABEV3.SA", "TWO3.SA", "GONE3.SA", "NEW3.SA", "ABEV3"], "company_hint": ["Ambev", "Ambev", "Ambev", "Ambev", "Ambev"]})
    _, cross = build(home, uni)
    assert cross.set_index("firm_id").match.to_dict() == {"ABEV3.SA": "ticker", "TWO3.SA": "ambiguous", "GONE3.SA": "unmatched", "NEW3.SA": "name_exact"}
    assert cross.set_index("firm_id").cnpj["ABEV3.SA"] == "22222222000122"  # the registered company, not the name


def test_missing_files_are_reported(tmp_path):
    status = ingest(DataHome(tmp_path), ["br_cvm_financials"])["br_cvm_financials"]
    assert status.startswith("unavailable") and "bpa_con.csv" in status
