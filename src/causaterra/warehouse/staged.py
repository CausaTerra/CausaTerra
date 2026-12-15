"""
causaterra.warehouse.staged
Sources whose input files are downloaded by hand into `<home>/reference/` (providers that
need a web form, an account or a licence click-through). `fetch` checks the files are
there and records their SHA-256 in the catalog; `build` parses them.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from causaterra.warehouse.home import DataHome
from causaterra.warehouse.sources import Source, SourceUnavailable


class StagedSource(Source):
    reference_files: ClassVar[tuple[str, ...]] = ()  # required, in <home>/reference/
    optional_reference_files: ClassVar[tuple[str, ...]] = ()
    download_from: ClassVar[str] = ""  # where to get the files (shown when missing)

    def reference_path(self, home: DataHome, name: str) -> Path:
        return home.reference / name

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        missing = [f for f in self.reference_files if not self.reference_path(home, f).exists()]
        if missing:
            raise SourceUnavailable(
                f"{self.name}: place {missing} in {home.reference}" + (f" (from {self.download_from})" if self.download_from else "")
            )
        names = [*self.reference_files, *self.optional_reference_files]
        return [p for p in (self.reference_path(home, f) for f in names) if p.exists()]

    def build(self, home: DataHome) -> list[Path]:
        self.fetch(home)  # fail clearly when offline builds lack their inputs
        return self.parse(home)

    def parse(self, home: DataHome) -> list[Path]:
        raise NotImplementedError


__all__ = ["StagedSource"]
