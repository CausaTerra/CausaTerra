"""
causaterra.warehouse.home
The data home: CausaTerra's own store of fetched free and open data, kept outside the
code repository. Studies never write here; they extract the slice they need into their
own folders (`causaterra.warehouse.extract`).

Layout:
    <home>/
      .env                 credentials for free-access APIs (API keys, account tokens)
      entities/            Parquet entity spine (`firms.parquet`, `facilities.parquet`,
                           `grid_regions.parquet`, `sectors.parquet`, `cloud_regions.parquet`,
                           `entity_links.parquet`)
      universe.csv         legacy master firm list fallback (superseded by `entities/firms.parquet`)
      catalog.json         per source: when fetched/built, files with SHA-256, DataMeta, package version
      reference/           hand-staged downloads (factor workbooks, index lists)
      raw/<source>/        immutable downloads, as received
      processed/           normalized tables per source (`.parquet` preferred; `.csv` supported)
      panels/              assembled panels

The home is `$CAUSATERRA_HOME` when set; else the repository's `data/` folder when
CausaTerra runs from its source checkout (git-ignored apart from its README); else
`~/.causaterra`.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from causaterra.core.keys import ENTITY_TABLES, preserve_string_identifiers

ENV_VAR = "CAUSATERRA_HOME"
_REPO_ROOT = Path(__file__).resolve().parents[3]  # src/causaterra/warehouse/home.py -> repository


def default_home() -> Path:
    """`$CAUSATERRA_HOME`, else `<repository>/data` in a source checkout, else `~/.causaterra`."""
    if os.environ.get(ENV_VAR):
        return Path(os.environ[ENV_VAR])
    if (_REPO_ROOT / "pyproject.toml").exists() and (_REPO_ROOT / "src" / "causaterra").is_dir():
        return _REPO_ROOT / "data"
    return Path.home() / ".causaterra"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_table_path(folder: Path, name: str | Path) -> Path:
    """
    Resolve a table inside `folder`, preferring an exact match first, then `<stem>.parquet`,
    then `<stem>.csv` so Parquet and CSV sources interoperate seamlessly.
    """
    p = Path(name)
    if p.is_absolute():
        if p.exists():
            return p
        stem_p = p.with_suffix(".parquet")
        if stem_p.exists():
            return stem_p
        stem_c = p.with_suffix(".csv")
        if stem_c.exists():
            return stem_c
        return p

    exact = folder / p
    if exact.exists():
        return exact
    pq = folder / p.with_suffix(".parquet")
    if pq.exists():
        return pq
    csv = folder / p.with_suffix(".csv")
    if csv.exists():
        return csv
    return exact


def read_table_file(path: str | Path, **csv_kwargs: Any) -> pd.DataFrame:
    """Read a `.parquet` or `.csv` table, preserving string identifier types."""
    p = Path(path)
    if p.suffix.lower() == ".parquet":
        return pd.read_parquet(p)
    csv_kwargs.setdefault("low_memory", False)
    return pd.read_csv(p, **csv_kwargs)


def write_table_file(df: pd.DataFrame, path: str | Path) -> Path:
    """Write `df` to `.parquet` (preserving string identifier leading zeros) or `.csv`."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.suffix.lower() == ".parquet":
        clean = preserve_string_identifiers(df)
        clean.to_parquet(p, index=False)
    else:
        df.to_csv(p, index=False)
    return p


class DataHome:
    def __init__(self, root: str | Path | None = None):
        if root is None:
            root = default_home()
        self.root = Path(root).expanduser().resolve()

    def __repr__(self) -> str:
        return f"DataHome({str(self.root)!r})"

    # Folders & Entity Spine --------------------------------------------------
    @property
    def entities(self) -> Path:
        """Directory holding the Parquet multi-entity spine (`firms`, `facilities`, `entity_links`, ...)."""
        return self._dir("entities")

    def entity_path(self, kind: str) -> Path:
        if kind not in ENTITY_TABLES:
            raise ValueError(f"Unknown entity table {kind!r}; expected one of {sorted(ENTITY_TABLES)}.")
        return self.entities / f"{kind}.parquet"

    def write_entity(self, kind: str, df: pd.DataFrame) -> Path:
        """Validate minimum schema, preserve leading-zero string IDs, and write `entities/<kind>.parquet`."""
        path = self.entity_path(kind)
        return write_table_file(preserve_string_identifiers(df), path)

    def read_entity(self, kind: str) -> pd.DataFrame:
        """Read `entities/<kind>.parquet` (falling back to legacy `universe.csv` for `'firms'` if needed)."""
        path = self.entity_path(kind)
        if path.exists():
            return preserve_string_identifiers(pd.read_parquet(path))
        if kind == "firms" and self.universe.exists():
            return preserve_string_identifiers(pd.read_csv(self.universe, dtype=str))
        raise FileNotFoundError(f"Entity table {kind!r} not found at {path}")

    @property
    def universe(self) -> Path:
        """Legacy master firm list path (`<home>/universe.csv`); new sources use `entities/firms.parquet`."""
        return self.root / "universe.csv"

    @property
    def processed(self) -> Path:
        return self._dir("processed")

    @property
    def reference(self) -> Path:
        return self._dir("reference")

    @property
    def panels(self) -> Path:
        return self._dir("panels")

    def raw(self, source: str) -> Path:
        return self._dir("raw", source)

    def _dir(self, *parts: str) -> Path:
        path = self.root.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def resolve_processed(self, name: str | Path) -> Path:
        return resolve_table_path(self.processed, name)

    # Credentials -------------------------------------------------------------
    def credential(self, name: str) -> str | None:
        """A credential from the environment, else from `<home>/.env` (KEY=value lines)."""
        if os.environ.get(name):
            return os.environ[name]
        env = self.root / ".env"
        if env.exists():
            for line in env.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    if key.strip() == name:
                        return value.strip().strip('"').strip("'")
        return None

    # Catalog -----------------------------------------------------------------
    @property
    def catalog_path(self) -> Path:
        return self.root / "catalog.json"

    def catalog(self) -> dict[str, Any]:
        if not self.catalog_path.exists():
            return {}
        return json.loads(self.catalog_path.read_text(encoding="utf-8"))

    def record(self, source: str, stage: str, files: list[Path], **info: Any) -> dict[str, Any]:
        """Record a fetch or build of `source`: time, package version, and each file's SHA-256."""
        from causaterra import __version__

        catalog = self.catalog()
        entry = catalog.setdefault(source, {})
        entry[stage] = {
            "at_utc": datetime.now(timezone.utc).isoformat(),
            "causaterra_version": __version__,
            "files": {
                str(p.relative_to(self.root)).replace("\\", "/"): {"sha256": _sha256(p), "bytes": p.stat().st_size}
                for p in sorted(files)
                if p.is_file()
            },
            **info,
        }
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.catalog_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(catalog, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.catalog_path)
        return entry[stage]


__all__ = [
    "DataHome",
    "ENV_VAR",
    "default_home",
    "read_table_file",
    "resolve_table_path",
    "write_table_file",
]
