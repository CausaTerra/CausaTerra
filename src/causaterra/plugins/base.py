"""
causaterra.plugins.base
Abstract base class for pluggable data ingestion adapters.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd

from causaterra.core.licence import DataMeta


def default_raw_dir() -> Path:
    """Default folder for local adapter files: `data/raw` under the current working directory."""
    return Path.cwd() / "data" / "raw"


class BaseDataAdapter(ABC):
    """
    Abstract base class for study-local or proprietary/licensed data overlay adapters.

    Free and open-access public sources belong in `causaterra.warehouse.Source`; adapters here
    load study-local files or licensed institutional exports (e.g. WRDS, CDP, I/B/E/S, TRACE)
    and declare their `DataMeta` licence tier for `RunManifest` deposit checks.
    """

    name: str = "base"
    provider: ClassVar[str] = ""
    pillar: ClassVar[tuple[str, ...]] = ("general",)
    unit_key: ClassVar[str] = "firm"
    frequency: ClassVar[str] = "year"
    licence: ClassVar[str] = "unspecified"
    attribution: ClassVar[str] = ""
    redistribution: ClassVar[str] = "proprietary"

    @property
    def meta(self) -> DataMeta:
        return DataMeta(
            name=self.name,
            provider=self.provider,
            pillar=self.pillar,
            unit_key=self.unit_key,
            frequency=self.frequency,
            licence=self.licence,
            attribution=self.attribution,
            redistribution=self.redistribution,
            tier="local",
        )

    @abstractmethod
    def fetch(self, **kwargs: Any) -> pd.DataFrame | None:
        """Fetch raw data from the source, or return None if unavailable."""

    def normalize(self, df: pd.DataFrame) -> pd.DataFrame:
        """Normalize columns, types, and derived fields. Override as needed."""
        return df.copy()

    def validate(self, df: pd.DataFrame) -> bool:
        """Validate normalized data. Returns True if valid."""
        return isinstance(df, pd.DataFrame) and not df.empty

    def load(self, **kwargs: Any) -> pd.DataFrame | None:
        """Execute fetch -> normalize -> validate pipeline."""
        raw = self.fetch(**kwargs)
        if raw is None:
            return None
        norm = self.normalize(raw)
        if not self.validate(norm):
            raise ValueError(f"Adapter '{self.name}' returned invalid or empty data.")
        return norm
