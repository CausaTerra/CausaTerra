"""
causaterra.plugins.base
Abstract base class for pluggable data ingestion adapters.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pathlib import Path

import pandas as pd


def default_raw_dir() -> Path:
    """Default folder for local adapter files: `data/raw` under the current working directory."""
    return Path.cwd() / "data" / "raw"


class BaseDataAdapter(ABC):
    """Abstract base class for CausaTerra data source adapters."""

    name: str = "base"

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
