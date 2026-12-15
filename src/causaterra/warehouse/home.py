"""
causaterra.warehouse.home
The data home: CausaTerra's own store of fetched free and open data, kept outside the
code repository. Studies never write here; they extract the slice they need into their
own folders (`causaterra.warehouse.extract`).

Layout:
    <home>/
      .env                 credentials for free-access APIs (API keys, account tokens)
      universe.csv         master firm list: ticker, company_hint, jurisdiction, sector, ...
      catalog.json         per source: when fetched/built, files with SHA-256, package version
      reference/           hand-staged downloads (factor workbooks, index lists)
      raw/<source>/        immutable downloads, as received
      processed/           one normalized table set per source (the assembly inputs)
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


class DataHome:
    def __init__(self, root: str | Path | None = None):
        if root is None:
            root = default_home()
        self.root = Path(root).expanduser().resolve()

    def __repr__(self) -> str:
        return f"DataHome({str(self.root)!r})"

    # Folders -----------------------------------------------------------------
    @property
    def universe(self) -> Path:
        """The master firm list sources map provider records onto (unit id, name, jurisdiction, sector, ...)."""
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


__all__ = ["DataHome", "ENV_VAR", "default_home"]
