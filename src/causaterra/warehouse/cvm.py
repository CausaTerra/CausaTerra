"""
causaterra.warehouse.cvm
`br_cvm_financials`: key figures from the consolidated annual statements (DFP) of companies registered with Brazil's securities
regulator, the CVM. Reads local files only; nothing is requested over the network.

CVM's own server refused an automated request (HTTP 403, 2026-12-16), so the files come from a published copy:
Perlin, M., "Annual Financial Reports from the DFP System", Harvard Dataverse, https://doi.org/10.7910/DVN/7VVX4J
(version 6.0, queried from CVM on 2025-04-07, marked CC0 1.0 there; CVM's portal is reported to publish the data under ODbL,
which was not read). Download these three in their original CSV format into `raw/br_cvm_financials/`:

- `bpa_con.csv`  <- "DF Consolidado - Balanço Patrimonial Ativo"
- `bpp_con.csv`  <- "DF Consolidado - Balanço Patrimonial Passivo"
- `dre_con.csv`  <- "DF Consolidado - Demonstração do Resultado"

Figures, in BRL (the files' thousands are multiplied out), for the latest version of each filing:

- `total_assets`: account 1.
- `total_debt`: current plus non-current loans and financing (2.01.04 + 2.02.01), only where both carry that name. Banks and
  insurers use other charts of accounts, so theirs is missing. Lease liabilities are included only where the filer put them there.
- `equity`: the level-two "Patrimônio Líquido" account, including non-controlling interests.
- `revenue`: account 3.01 (for banks, income from financial intermediation; see `revenue_label`).
- `net_income`: consolidated profit for the period, including the non-controlling share.

`fiscal_year` is the calendar year in which the period ends. Companies that file no consolidated statements are absent.
An account reported twice with different values is left missing.

Linking a universe (the statement files carry CNPJ, CVM code and legal name, but no ticker): a `cnpj` column, else `cd_cvm`,
else, for rows that look Brazilian (ticker ending `.SA`, `jurisdiction` Brazil or `country_iso3` BRA), the ticker, else an exact
normalised-name match of `name` / `company_hint` that is unique. Nothing fuzzy is accepted. With a universe only linked firms
are written.

Ticker linking is optional. It reads the CVM registration form's securities table (FCA `valor_mobiliario`, columns
`codigo_negociacao` and `cnpj_companhia`) from any `*valor_mobiliario*.parquet` under `raw/br_cvm_financials/`, as published by
the independent mirror https://github.com/SidneyBissoli/cvmdata (releases `mirror-companhias-fca-latest`; data reported under
ODbL: attribution and share-alike). A ticker registered to several companies is `ambiguous`; one registered to a company with no
statements here is `unmatched` and is not then matched by name.

Outputs: `br_cvm_firm_years.parquet` and `br_cvm_crosswalk.parquet` (empty without a universe).
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import pandas as pd

from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source
from causaterra.warehouse.spine import _text, normalize_name

FILES = ("bpa_con.csv", "bpp_con.csv", "dre_con.csv")
DOI = "https://doi.org/10.7910/DVN/7VVX4J"
USECOLS = ["CNPJ_CIA", "CD_CVM", "DT_REFER", "DT_FIM_EXERC", "DENOM_CIA", "VERSAO", "MOEDA", "ESCALA_MOEDA", "ORDEM_EXERC", "CD_CONTA", "DS_CONTA", "VL_CONTA"]
SCALES = {"MIL": 1000.0, "UNIDADE": 1.0}
KEY = ["cnpj", "fiscal_year"]
FIGURES = ["total_assets", "total_debt", "equity", "revenue", "net_income"]
COLUMNS = ["firm_id", "cnpj", "cd_cvm", "company_name", "fiscal_year", "period_end", *FIGURES, "revenue_label", "currency"]
CROSSWALK_COLUMNS = ["firm_id", "cnpj", "company_name", "match"]
_NET_INCOME = {"lucro prejuizo consolidado do periodo", "lucro ou prejuizo liquido consolidado do periodo"}


def _plain(text: object) -> str:
    s = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def digits(value: object) -> str | None:
    """A CNPJ or CVM code as digits only."""
    d = re.sub(r"\D", "", str(value)) if value is not None else ""
    return d or None


def read_statement(path: Path) -> pd.DataFrame:
    """Rows of one statement file: latest version of each filing, current period, BRL units, one value per account."""
    x = pd.read_csv(path, usecols=USECOLS, dtype=str, keep_default_na=False, encoding="utf-8")
    x = x[x.ORDEM_EXERC.map(_plain).eq("ultimo") & x.MOEDA.eq("REAL")]
    unknown = set(x.ESCALA_MOEDA) - set(SCALES)
    if unknown:
        raise ValueError(f"{path.name}: unknown ESCALA_MOEDA {sorted(unknown)}")
    x = x.assign(VERSAO=pd.to_numeric(x.VERSAO))
    x = x[x.VERSAO == x.groupby(["CNPJ_CIA", "DT_REFER"]).VERSAO.transform("max")]
    x = x.assign(value=pd.to_numeric(x.VL_CONTA, errors="coerce") * x.ESCALA_MOEDA.map(SCALES), cnpj=x.CNPJ_CIA.map(digits),
                 fiscal_year=x.DT_FIM_EXERC.str[:4].astype(int))
    x = x[x.DT_FIM_EXERC == x.groupby(KEY).DT_FIM_EXERC.transform("max")]  # a changed year-end can give two periods in a year
    x = x.drop_duplicates([*KEY, "CD_CONTA", "value"])
    x = x[~x.duplicated([*KEY, "CD_CONTA"], keep=False)]  # two different values: not guessed
    return x.assign(label=x.DS_CONTA.map(_plain))


def firm_years(bpa: pd.DataFrame, bpp: pd.DataFrame, dre: pd.DataFrame) -> pd.DataFrame:
    """One row per company and fiscal year from the three `read_statement` frames."""
    names = ["cnpj", "fiscal_year", "CD_CVM", "DENOM_CIA", "DT_FIM_EXERC"]
    base = pd.concat([f[names] for f in (bpa, bpp, dre)]).drop_duplicates(KEY).set_index(KEY)

    def series(frame: pd.DataFrame) -> pd.Series:
        return frame.sort_values("CD_CONTA").drop_duplicates(KEY, keep="last").set_index(KEY).value

    loans = bpp[bpp.CD_CONTA.isin(["2.01.04", "2.02.01"]) & bpp.label.eq("emprestimos e financiamentos")]
    level2 = r"^\d\.\d\d$"
    revenue = dre[dre.CD_CONTA == "3.01"]
    out = base.assign(
        total_assets=series(bpa[bpa.CD_CONTA == "1"]),
        total_debt=loans.groupby(KEY).value.sum(min_count=2),
        equity=series(bpp[bpp.CD_CONTA.str.match(level2) & bpp.label.str.startswith("patrimonio liquido")]),
        revenue=series(revenue),
        net_income=series(dre[dre.CD_CONTA.str.match(level2) & dre.label.isin(_NET_INCOME)]),
        revenue_label=revenue.set_index(KEY).DS_CONTA,
        currency="BRL",
    ).reset_index()
    return out.rename(columns={"CD_CVM": "cd_cvm", "DENOM_CIA": "company_name", "DT_FIM_EXERC": "period_end"})


def looks_brazilian(row: pd.Series) -> bool:
    return (_text(row, "ticker") or _text(row, "firm_id") or "").upper().endswith(".SA") \
        or (_text(row, "jurisdiction") or "").lower() == "brazil" or (_text(row, "country_iso3") or "").upper() == "BRA"


def read_tickers(folder: Path) -> dict[str, set[str]]:
    """Trading code -> CNPJs from the FCA securities tables under `folder`; empty when there are none."""
    out: dict[str, set[str]] = {}
    for path in sorted(folder.rglob("*valor_mobiliario*.parquet")):
        x = pd.read_parquet(path, columns=["codigo_negociacao", "cnpj_companhia"]).dropna()
        for code, cnpj in zip(x.codigo_negociacao, x.cnpj_companhia, strict=True):
            if (code := str(code).strip().upper()) and (cnpj := digits(cnpj)):
                out.setdefault(code, set()).add(cnpj.zfill(14))
    return out


def link_universe(uni: pd.DataFrame, companies: pd.DataFrame, tickers: dict[str, set[str]] | None = None) -> pd.DataFrame:
    """`firm_id, cnpj, company_name, match` for the universe's Brazilian firms (`match`: cnpj, cd_cvm, ticker, name_exact, ambiguous, unmatched)."""
    latest = companies.sort_values("fiscal_year").drop_duplicates("cnpj", keep="last")
    name_of = dict(zip(latest.cnpj, latest.company_name, strict=True))
    by_code = {int(c): n for c, n in zip(latest.cd_cvm, latest.cnpj, strict=True) if str(c).isdigit()}
    by_name: dict[str, set[str]] = {}
    for cnpj, name in zip(companies.cnpj, companies.company_name, strict=True):  # earlier legal names count too
        by_name.setdefault(normalize_name(name), set()).add(cnpj)
    rows = []
    for _, r in uni.iterrows():
        cnpj, code = digits(_text(r, "cnpj")), digits(_text(r, "cd_cvm"))
        found, match = None, "unmatched"
        if cnpj:
            found, match = (cnpj.zfill(14), "cnpj") if cnpj.zfill(14) in name_of else (None, "unmatched")
        elif code:
            found = by_code.get(int(code))
            match = "cd_cvm" if found else "unmatched"
        elif looks_brazilian(r) and (listed := (tickers or {}).get((_text(r, "ticker") or _text(r, "firm_id") or "").upper().removesuffix(".SA"))):
            if len(listed) > 1:
                match = "ambiguous"
            elif (only := next(iter(listed))) in name_of:
                found, match = only, "ticker"
        elif looks_brazilian(r):
            hits: set[str] = set()
            for col in ("name", "company_hint"):
                if key := normalize_name(_text(r, col)):
                    hits |= by_name.get(key, set())
            found, match = (next(iter(hits)), "name_exact") if len(hits) == 1 else (None, "ambiguous" if hits else "unmatched")
        else:
            continue
        rows.append({"firm_id": str(r["firm_id"]), "cnpj": found, "company_name": name_of.get(found), "match": match})
    return pd.DataFrame(rows, columns=CROSSWALK_COLUMNS)


@register_source
class BRCVMFinancials(Source):
    name = "br_cvm_financials"
    provider = "Comissão de Valores Mobiliários (Brazil), DFP statements, copy published by M. Perlin on Harvard Dataverse"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "year"
    licence = "CVM open data (reported ODbL 1.0); Dataverse statement copy marked CC0 1.0"
    attribution = f"CVM open data; Perlin, M., Annual Financial Reports from the DFP System, Harvard Dataverse, {DOI}; FCA tables, where used, from the cvmdata mirror (github.com/SidneyBissoli/cvmdata, ODbL)"
    redistribution = "open"
    tier = "bulk"  # reads local files; the universe is optional
    outputs = ("br_cvm_firm_years.parquet", "br_cvm_crosswalk.parquet")

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        folder = home.raw(self.name)
        missing = [f for f in FILES if not (folder / f).exists()]
        if missing:
            raise SourceUnavailable(f"{self.name}: download {missing} from {DOI} (original CSV format) into {folder}")
        return [folder / f for f in FILES]

    def build(self, home: DataHome) -> list[Path]:
        table = firm_years(*(read_statement(p) for p in self.fetch(home)))
        uni = self.target_universe(home)
        if uni is None or uni.empty:
            cross = pd.DataFrame(columns=CROSSWALK_COLUMNS)
            out = table.assign(firm_id=None)
        else:
            uni = uni.copy()
            if "firm_id" not in uni.columns:
                if "ticker" not in uni.columns:
                    raise SourceUnavailable(f"{self.name}: the universe needs a firm_id (or ticker) column")
                uni["firm_id"] = uni["ticker"]
            cross = link_universe(uni.drop_duplicates("firm_id"), table, read_tickers(home.raw(self.name)))
            out = table.merge(cross.dropna(subset=["cnpj"])[["firm_id", "cnpj"]], on="cnpj", how="inner")
        out = out[COLUMNS].sort_values(["cnpj", "fiscal_year", "firm_id"]).reset_index(drop=True)
        return [write_table_file(out, home.processed / self.outputs[0]), write_table_file(cross, home.processed / self.outputs[1])]


__all__ = ["BRCVMFinancials", "digits", "firm_years", "link_universe", "read_statement"]
