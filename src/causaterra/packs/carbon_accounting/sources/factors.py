"""
causaterra.packs.carbon_accounting.sources.factors
Emission-factor and input-output reference tables, parsed from files staged in the data
home's `reference/` folder:

- `useeio_factors`: US EPA Supply Chain GHG Emission Factors (USEEIO) v1.4.0
- `exiobase_classifications`: EXIOBASE 3 hybrid v3.3.18 classification sheets
- `exiobase_hiot_extensions`: EXIOBASE 3 hybrid MR-HIOT 2011 extension sheets
- `uk_desnz_factors`: UK government GHG conversion factors (flat format)
- `ipcc_efdb`: IPCC Emission Factor Database export
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from causaterra.warehouse.home import DataHome
from causaterra.warehouse.sources import register_source
from causaterra.warehouse.staged import StagedSource


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in name.lower()).strip("_")


@register_source
class USEEIOFactors(StagedSource):
    name = "useeio_factors"
    provider = "US EPA, Supply Chain GHG Emission Factors for US Commodities and Industries v1.4.0 (public domain)"
    pillar = ("carbon_accounting", "lcsa")
    unit_key = "sector"
    frequency = "static"
    licence = "US Public Domain"
    redistribution = "open"
    download_from = "US EPA Supply Chain GHG Emission Factors data release"
    reference_files = ("SupplyChainGHGEmissionFactorsv1.4.0.xlsx",)
    outputs = ("useeio_v1_4_factors.csv",)

    def parse(self, home: DataHome) -> list[Path]:
        xl = pd.ExcelFile(self.reference_path(home, self.reference_files[0]))
        sheet = next((s for s in xl.sheet_names if "co2e" in s.lower()), xl.sheet_names[0])
        out = home.processed / self.outputs[0]
        xl.parse(sheet).to_csv(out, index=False)
        return [out]


@register_source
class EXIOBASEClassifications(StagedSource):
    name = "exiobase_classifications"
    provider = "EXIOBASE 3 hybrid v3.3.18 classifications (EXIOBASE consortium, CC BY-SA 4.0)"
    pillar = ("carbon_accounting", "lcsa")
    unit_key = "sector"
    frequency = "static"
    licence = "CC-BY-SA-4.0"
    redistribution = "open"
    download_from = "EXIOBASE 3 hybrid release on Zenodo"
    reference_files = ("EXIOBASE_Classifications_v_3_3_18.xlsx",)

    def parse(self, home: DataHome) -> list[Path]:
        xl = pd.ExcelFile(self.reference_path(home, self.reference_files[0]))
        written = []
        for sheet in xl.sheet_names:
            out = home.processed / f"exiobase_class_{_safe(sheet)}.csv"
            xl.parse(sheet).to_csv(out, index=False)
            written.append(out)
        return written


@register_source
class EXIOBASEHIOTExtensions(StagedSource):
    name = "exiobase_hiot_extensions"
    provider = "EXIOBASE 3 hybrid MR-HIOT 2011 v3.3.18 extensions (EXIOBASE consortium, CC BY-SA 4.0)"
    pillar = ("carbon_accounting", "lcsa")
    unit_key = "sector"
    frequency = "year"
    licence = "CC-BY-SA-4.0"
    redistribution = "open"
    download_from = "EXIOBASE 3 hybrid release on Zenodo"
    reference_files = ("MR_HIOT_2011_v3_3_18_extensions.xlsx",)
    sheets = ("Emiss_act", "Emiss_FD", "resource_act", "Land_act", "VA_act")

    def parse(self, home: DataHome) -> list[Path]:
        path = self.reference_path(home, self.reference_files[0])
        written = []
        for sheet in self.sheets:
            out = home.processed / f"exiobase_hiot_{sheet.lower()}.csv"
            pd.read_excel(path, sheet_name=sheet).to_csv(out, index=False)
            written.append(out)
        return written


@register_source
class UKDESNZFactors(StagedSource):
    name = "uk_desnz_factors"
    year = 2026
    provider = f"UK DESNZ, Greenhouse gas reporting: conversion factors {year}, flat format (Open Government Licence v3.0)"
    pillar = ("carbon_accounting", "lcsa")
    unit_key = "sector"
    frequency = "year"
    licence = "OGL-UK-3.0"
    redistribution = "open"
    download_from = "GOV.UK 'Greenhouse gas reporting: conversion factors' collection"
    reference_files = (f"ghg-conversion-factors-{year}-flat-format-revised.xlsx",)
    outputs = (f"uk_desnz_{year}_factors.csv",)

    def parse(self, home: DataHome) -> list[Path]:
        df = pd.read_excel(self.reference_path(home, self.reference_files[0]), sheet_name="Factors by Category", header=5)
        df = df.dropna(subset=["ID", f"GHG Conversion Factor {self.year}"], how="all")
        out = home.processed / self.outputs[0]
        df.to_csv(out, index=False)
        return [out]


@register_source
class IPCCEFDB(StagedSource):
    name = "ipcc_efdb"
    provider = "IPCC Emission Factor Database (EFDB) query export"
    pillar = ("carbon_accounting", "lcsa", "climate")
    unit_key = "sector"
    frequency = "static"
    licence = "IPCC Open Data Terms"
    redistribution = "open"
    download_from = "the IPCC EFDB web query (export to Excel)"
    reference_files = ("EFDB_output.xlsx",)
    outputs = ("ipcc_efdb_factors.csv",)

    def parse(self, home: DataHome) -> list[Path]:
        df = pd.read_excel(self.reference_path(home, self.reference_files[0]), sheet_name="Sheet1")
        for col in df.select_dtypes(include=["object", "string"]).columns:
            df[col] = df[col].apply(lambda v: v.strip() if isinstance(v, str) else v)
        out = home.processed / self.outputs[0]
        df.to_csv(out, index=False)
        return [out]
