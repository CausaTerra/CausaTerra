"""
causaterra.warehouse.ember
`ember_yearly_electricity` (`tier="bulk"`, `redistribution="open"`): Ember's Yearly Electricity Data, the "Total generation"
rows for every area and year: generation (TWh), emissions (MtCO2e) and emissions intensity (gCO2e/kWh, also as tCO2e/MWh).
Ember states that its electricity data is open under CC BY 4.0 (ember-energy.org/data, read 2026-12-16); credit Ember.

One public file, no key: `files.ember-energy.org/public-downloads/generation/outputs/release_generation_yearly_global.csv`
(about 16 MB). The file is downloaded again only when its ETag changes (a conditional request, so an unchanged file costs one
small answer). The file is replaced on Ember's schedule, so the table reflects Ember's latest release at fetch time.

All 200+ areas are kept. Which areas make up a study's jurisdictions (SP10 averaged France and Germany for the EU) is study
configuration: see `causaterra.packs.carbon_accounting.grid_intensity.jurisdiction_grid_intensity`. Ember has no Hong Kong rows
(checked 2026-12-16), so a mapping that names Hong Kong gets none, as in SP10.

Ember announced a July 2026 change to its download format. The yearly file still has the layout this source reads; if a
required column is missing the build stops with a clear message instead of guessing.
"""

from __future__ import annotations

import gzip
import io
import json
import urllib.error
from pathlib import Path

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import Source, SourceUnavailable, register_source

URL = "https://files.ember-energy.org/public-downloads/generation/outputs/release_generation_yearly_global.csv"
REQUIRED = ("Area", "Year", "Electricity source", "Generation (TWh)", "Emissions intensity (gCO2e/kWh)")
RAW = "release_generation_yearly_global.csv.gz"


@register_source
class EmberYearlyElectricity(Source):
    name = "ember_yearly_electricity"
    provider = "Ember, Yearly Electricity Data (ember-energy.org)"
    pillar = ("general", "carbon_accounting", "climate")
    unit_key = "grid_region"
    frequency = "year"
    licence = "CC BY 4.0, as stated by Ember (read 2026-12-16)"
    attribution = "Ember (ember-energy.org), Yearly Electricity Data, CC BY 4.0"
    redistribution = "open"
    tier = "bulk"
    outputs = ("ember_total_generation.parquet",)

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        raw_dir = home.raw(self.name)
        dest, state_path = raw_dir / RAW, raw_dir / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        headers = {"Accept": "text/csv"}
        if dest.exists() and state.get("etag") and not refresh:
            headers["If-None-Match"] = state["etag"]
        try:
            body, hdr = http.get_with_headers(URL, timeout=300, headers=headers)
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and dest.exists():
                return [dest]  # unchanged since the saved copy
            raise SourceUnavailable(f"{self.name}: HTTP {exc.code}; nothing changed; re-run later") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{self.name}: request failed ({type(exc).__name__}); nothing changed; re-run later") from None
        if not body.lstrip().startswith(b"Area,"):
            raise SourceUnavailable(f"{self.name}: the file does not look like Ember's yearly CSV (changed layout or a block page); nothing changed")
        raw_dir.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(gzip.compress(body, mtime=0))
        tmp.replace(dest)
        state_path.write_text(json.dumps({"etag": hdr.get("etag"), "last_modified": hdr.get("last-modified")}), encoding="utf-8")
        return [dest]

    def build(self, home: DataHome) -> list[Path]:
        src = home.raw(self.name) / RAW
        if not src.exists():
            raise SourceUnavailable(f"{self.name}: nothing fetched yet ({src.parent}); fetch first")
        df = pd.read_csv(io.BytesIO(gzip.decompress(src.read_bytes())), low_memory=False)
        missing = [c for c in REQUIRED if c not in df.columns]
        if missing:
            raise SourceUnavailable(f"{self.name}: Ember's file no longer has the columns {missing}; the layout changed")
        tot = df[df["Electricity source"].astype(str).str.lower() == "total generation"]
        out = pd.DataFrame({
            "area": tot["Area"], "iso3": tot["ISO 3 code"] if "ISO 3 code" in tot.columns else None, "year": tot["Year"].astype(int),
            "area_type": tot["Area type"] if "Area type" in tot.columns else None,
            "generation_twh": pd.to_numeric(tot["Generation (TWh)"], errors="coerce"),
            "emissions_mtco2e": pd.to_numeric(tot["Emissions (MtCO2e)"], errors="coerce") if "Emissions (MtCO2e)" in tot.columns else float("nan"),
            "intensity_gco2e_kwh": pd.to_numeric(tot["Emissions intensity (gCO2e/kWh)"], errors="coerce"),
        })
        out["tco2e_per_mwh"] = out["intensity_gco2e_kwh"] / 1000.0  # g/kWh == kg/MWh
        out = out.sort_values(["area", "year"]).reset_index(drop=True)
        return [write_table_file(out, home.processed / self.outputs[0])]


__all__ = ["EmberYearlyElectricity"]
