"""
causaterra.warehouse.extract
Build a study's panel from the data home and write it into the study's own folder.

The study's `extract:` config section names its firm universe and its own rules; the
panel is assembled from the data home's processed tables for that universe only, then
optionally cut to years and columns. Next to the panel, `<panel>.provenance.json` records
the data home, **only** the exact processed/study files actually read by the recipe with
their SHA-256, each source's `DataMeta` licence, and a Zenodo redistribution verdict.

When `public_deposit=True` (or `--public-deposit` on the CLI), `extract_panel` also emits
a Zenodo-safe `<stem>_public.<ext>` (redacting `fetch_only` and `proprietary` columns)
plus `<panel>.public_deposit.json` with per-column SHA-256 hashes and rebuild commands.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from causaterra.core.datapackage import data_package
from causaterra.core.licence import DataMeta, evaluate_deposit_verdict, split_public_deposit
from causaterra.core.portable import local_folders, portable_path, portable_settings, sweep
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import source_for_output

RECIPES = ("carbon_accounting",)
EXTRACT_KEYS = {
    "recipe",
    "universe",
    "regime_rules",
    "ex_ante_base_years",
    "overlays",
    "years",
    "columns",
    "out",
    "recipe_options",
    "public_deposit",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _study_inputs(paths: list[Any], study_dir: Path, home_root: Path) -> list[dict[str, Any]]:
    """One record per input file. A list, because two external files may share a saved path."""
    files = dict.fromkeys(Path(p).resolve() for p in paths if Path(p).is_file())
    return [
        {"path": portable_path(p, study_dir, home_root), "sha256": _sha256(p), "size_bytes": p.stat().st_size}
        for p in files
    ]


def _write_saved_json(path: Path, data: dict[str, Any], study_dir: Path, home_root: Path) -> None:
    """Write `data` as JSON with no local folder in any key or string."""
    plain = json.loads(json.dumps(data, default=str))  # so that `Path` values are swept too
    swept = sweep(plain, local_folders(study_dir, home_root))
    path.write_text(json.dumps(swept, indent=2), encoding="utf-8")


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


def _resolve_consumed_sources(
    recipe: Any, home: DataHome, catalog: dict[str, Any], present_columns: set[str]
) -> tuple[list[DataMeta], dict[str, list[str]], set[str]]:
    """
    Map exact consumed files in `recipe.consumed_files` to `DataMeta` definitions,
    `column_origins` (`column -> [source_name, ...]`), and consumed catalog source names.
    """
    overlay_by_resolved: dict[Path, Any] = {}
    for ov in getattr(recipe, "overlays", ()):
        p = recipe.path(ov.file)
        if p is not None and p.exists():
            overlay_by_resolved[p.resolve()] = ov

    # Map relative catalog file paths -> (source_name, meta_dict)
    catalog_file_map: dict[Path, tuple[str, dict[str, Any] | None]] = {}
    for src_name, entry in catalog.items():
        build_info = entry.get("build") or {}
        meta_dict = build_info.get("meta")
        for rel_file in (build_info.get("files") or {}).keys():
            catalog_file_map[(home.root / rel_file).resolve()] = (src_name, meta_dict)

    metas: dict[str, DataMeta] = {}
    col_origins: dict[str, list[str]] = {}
    consumed_catalog_sources: set[str] = set()

    for fpath in recipe.consumed_files:
        resolved = fpath.resolve()
        meta: DataMeta
        if resolved in overlay_by_resolved:
            ov = overlay_by_resolved[resolved]
            src_obj = source_for_output(resolved.name)
            if src_obj is not None and ov.licence == "unspecified" and ov.redistribution == "open" and not ov.provider:
                meta = src_obj.meta
                consumed_catalog_sources.add(src_obj.name)
            else:
                ov_name = f"overlay:{resolved.stem}"
                meta = DataMeta(
                    name=ov_name,
                    provider=ov.provider or resolved.name,
                    licence=ov.licence,
                    redistribution=ov.redistribution,
                    tier="local" if not resolved.is_relative_to(home.root) else "bulk",
                )
        elif resolved in catalog_file_map:
            src_name, meta_dict = catalog_file_map[resolved]
            consumed_catalog_sources.add(src_name)
            if meta_dict:
                meta = DataMeta.from_dict(meta_dict)
            else:
                src_obj = source_for_output(resolved.name)
                meta = src_obj.meta if src_obj is not None else DataMeta(name=src_name)
        else:
            src_obj = source_for_output(resolved.name)
            if src_obj is not None:
                meta = src_obj.meta
                consumed_catalog_sources.add(src_obj.name)
            else:
                meta = DataMeta(name=resolved.stem, provider=resolved.name)

        metas[meta.name] = meta
        for col in sorted(recipe.file_columns.get(resolved, set())):
            if col in present_columns:
                origins = col_origins.setdefault(col, [])
                if meta.name not in origins:
                    origins.append(meta.name)

    return [metas[k] for k in sorted(metas)], col_origins, consumed_catalog_sources


def extract_panel(
    cfg: dict[str, Any],
    *,
    study_dir: Path,
    home: DataHome | None = None,
    public_deposit: bool | None = None,
    study_config_name: str = "study.yaml",
) -> Path:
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
    write_table_file(panel, out)

    catalog = home.catalog()
    proc_root = home.processed.resolve()
    consumed_proc = sorted(
        {p for p in recipe.consumed_files if p.is_file() and p.resolve().is_relative_to(proc_root)},
        key=lambda p: p.name,
    )
    consumed_study_overlays = sorted(
        {p for p in recipe.consumed_files if p.is_file() and not p.resolve().is_relative_to(proc_root)},
        key=lambda p: str(p),
    )

    metas, col_origins, consumed_cat_names = _resolve_consumed_sources(
        recipe, home, catalog, set(panel.columns)
    )
    verdict = evaluate_deposit_verdict(metas, col_origins)

    study_input_paths = [
        recipe.universe,
        *([recipe.regime_rules] if isinstance(recipe.regime_rules, Path) else []),
        *consumed_study_overlays,
    ]
    settings = json.loads(json.dumps(cfg, default=str))
    provenance: dict[str, Any] = {
        "schema_version": "1.1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "recipe": recipe_name,
        "data_home": portable_path(home.root, study_dir, home.root),
        "panel": {"file": out.name, "sha256": _sha256(out), "rows": int(len(panel)), "columns": int(panel.shape[1])},
        "study_inputs": _study_inputs(study_input_paths, study_dir, home.root),
        "processed_files": {p.name: _sha256(p) for p in consumed_proc},
        "data_sources": [m.to_dict() for m in metas],
        "column_origins": col_origins,
        "deposit_verdict": verdict,
        "catalog": {
            name: {k: {"at_utc": v.get("at_utc")} for k, v in entry.items()}
            for name, entry in catalog.items()
            if name in consumed_cat_names
        },
        "config": portable_settings(settings, study_dir, home.root),
    }

    want_public = bool(cfg.get("public_deposit", False)) if public_deposit is None else bool(public_deposit)
    if want_public:
        public_df, dep_manifest = split_public_deposit(
            panel,
            key_cols=(recipe.unit_col, recipe.time_col),
            verdict=verdict,
            study_config=study_config_name,
        )
        pub_path = out.with_name(f"{out.stem}_public{out.suffix}")
        write_table_file(public_df, pub_path)
        dep_manifest_path = out.with_suffix(out.suffix + ".public_deposit.json")
        dep_manifest["public_panel_file"] = pub_path.name
        _write_saved_json(dep_manifest_path, dep_manifest, study_dir, home.root)
        descriptor, reason = data_package(
            public_df,
            file_name=pub_path.name,
            unit_col=recipe.unit_col,
            time_col=recipe.time_col,
            sources=provenance["data_sources"],
        )
        descriptor_path = out.with_name(f"{out.stem}_public.datapackage.json")
        _write_saved_json(descriptor_path, descriptor, study_dir, home.root)
        if reason:
            print(f"[Extract] {descriptor_path.name} has no primary key: {reason}.")
        provenance["public_deposit"] = {
            "public_panel": pub_path.name,
            "manifest": dep_manifest_path.name,
            "datapackage": descriptor_path.name,
            "redacted_columns": dep_manifest["redacted_columns"],
        }

    _write_saved_json(out.with_suffix(out.suffix + ".provenance.json"), provenance, study_dir, home.root)
    return out


__all__ = ["EXTRACT_KEYS", "RECIPES", "carbon_accounting_recipe", "extract_panel"]
