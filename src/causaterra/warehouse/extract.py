"""
causaterra.warehouse.extract
Build a study's panel from the data home and write it into the study's own folder.

The study's `extract:` config section names its firm universe and its own rules; the
panel is assembled from the data home's processed tables for that universe only (so
cross-firm quantities such as the ex-ante median use the study's firms), then optionally
cut to years and columns. Next to the panel, `<panel>.provenance.json` records the data
home, every processed file read with its SHA-256 and when it was fetched and built.

    extract:
      recipe: carbon_accounting
      universe: data/universe.csv          # unit, jurisdiction, sector, cohort labels
      regime_rules: data/regime_rules.csv   # jurisdiction, cohort_contains, start, end, regime
      ex_ante_base_years: [2018, 2019]
      overlays:                             # further firm-year files; `study: true` = in the study folder
        - {file: market_proxies.csv}
        - {file: data/bridge.csv, study: true, coalesce: {lei: [esef_lei]}}
      years: [2014, 2026]                   # optional
      columns: [ticker, year, CMW, ...]     # optional
      out: data/panel.csv

Relative study paths resolve against the config file's folder.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from causaterra.warehouse.home import DataHome

RECIPES = ("carbon_accounting",)
EXTRACT_KEYS = {"recipe", "universe", "regime_rules", "ex_ante_base_years", "overlays", "years", "columns", "out", "recipe_options"}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def carbon_accounting_recipe(cfg: dict[str, Any], home: DataHome, study_dir: Path):
    from causaterra.packs.carbon_accounting.assemble import Overlay, PanelRecipe

    def study_path(p: str | Path) -> Path:
        p = Path(p)
        return p if p.is_absolute() else (study_dir / p)

    overlays = []
    for ov in cfg.get("overlays", []) or []:
        ov = dict(ov)
        in_study = ov.pop("study", False)
        file = str(study_path(ov.pop("file"))) if in_study else ov.pop("file")
        overlays.append(Overlay(file=file, **ov))
    rules = cfg.get("regime_rules")
    if isinstance(rules, (str, Path)):
        rules = study_path(rules)
    return PanelRecipe(
        processed_dir=home.processed,
        universe=study_path(cfg["universe"]),
        regime_rules=rules,
        ex_ante_base_years=tuple(cfg.get("ex_ante_base_years", (2018, 2019))),
        overlays=overlays,
        **(cfg.get("recipe_options") or {}),
    )


def extract_panel(cfg: dict[str, Any], *, study_dir: Path, home: DataHome | None = None) -> Path:
    """Assemble the study's panel from the data home; write it and its provenance; return the panel path."""
    unknown = set(cfg) - EXTRACT_KEYS
    if unknown:
        raise ValueError(f"Unknown extract keys {sorted(unknown)}; expected {sorted(EXTRACT_KEYS)}")
    for key in ("universe", "out"):
        if key not in cfg:
            raise ValueError(f"extract needs {key!r}")
    recipe_name = cfg.get("recipe", "carbon_accounting")
    if recipe_name not in RECIPES:
        raise ValueError(f"Unknown recipe {recipe_name!r}; available: {list(RECIPES)}")
    home = home or DataHome()
    study_dir = Path(study_dir).resolve()

    from causaterra.packs.carbon_accounting.assemble import assemble_panel

    recipe = carbon_accounting_recipe(cfg, home, study_dir)
    panel = assemble_panel(recipe)
    if cfg.get("years"):
        lo, hi = cfg["years"]
        panel = panel[panel[recipe.time_col].between(lo, hi)]
    if cfg.get("columns"):
        missing = [c for c in cfg["columns"] if c not in panel.columns]
        if missing:
            raise KeyError(f"extract columns not in the assembled panel: {missing}")
        panel = panel[list(cfg["columns"])]

    out = Path(cfg["out"])
    out = out if out.is_absolute() else study_dir / out
    out.parent.mkdir(parents=True, exist_ok=True)
    panel.to_csv(out, index=False)

    catalog = home.catalog()
    read = sorted(p for p in home.processed.glob("*") if p.is_file())
    provenance = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "recipe": recipe_name,
        "data_home": str(home.root),
        "panel": {"file": out.name, "sha256": _sha256(out), "rows": int(len(panel)), "columns": int(panel.shape[1])},
        "study_inputs": {
            str(p): _sha256(p)
            for p in [recipe.universe, *([recipe.regime_rules] if isinstance(recipe.regime_rules, Path) else [])]
        },
        "processed_files": {p.name: _sha256(p) for p in read},
        "catalog": {name: {k: {"at_utc": v.get("at_utc")} for k, v in entry.items()} for name, entry in catalog.items()},
        "config": cfg,
    }
    out.with_suffix(out.suffix + ".provenance.json").write_text(
        json.dumps(provenance, indent=2, default=str), encoding="utf-8"
    )
    return out


__all__ = ["extract_panel"]
