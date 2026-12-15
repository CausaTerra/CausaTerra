"""
causaterra.adapters
Backward-compatible functional adapters + re-exported BaseDataAdapter plugin registry.
"""

from __future__ import annotations

from pathlib import Path
import pandas as pd

from causaterra.plugins import (
    BaseDataAdapter,
    get_adapter,
    list_adapters,
    register_adapter,
)
from causaterra.plugins.builtin import (
    BaseDosDadosAdapter,
    CDPC65Adapter,
    IBESOutcomesAdapter,
    RepRiskShocksAdapter,
    TRACESpreadsAdapter,
    WRDSFinancialsAdapter,
)


def load_cdp_c65(path: Path | None = None) -> pd.DataFrame | None:
    return CDPC65Adapter(path=path).load()


def load_wrds_financials(path: Path | None = None) -> pd.DataFrame | None:
    return WRDSFinancialsAdapter(path=path).load()


def load_ibes_outcomes(path: Path | None = None) -> pd.DataFrame | None:
    return IBESOutcomesAdapter(path=path).load()


def load_trace_spreads(path: Path | None = None) -> pd.DataFrame | None:
    return TRACESpreadsAdapter(path=path).load()


def load_reprisk_shocks(path: Path | None = None) -> pd.DataFrame | None:
    return RepRiskShocksAdapter(path=path).load()


__all__ = [
    "BaseDataAdapter",
    "BaseDosDadosAdapter",
    "CDPC65Adapter",
    "IBESOutcomesAdapter",
    "RepRiskShocksAdapter",
    "TRACESpreadsAdapter",
    "WRDSFinancialsAdapter",
    "get_adapter",
    "list_adapters",
    "load_cdp_c65",
    "load_ibes_outcomes",
    "load_reprisk_shocks",
    "load_trace_spreads",
    "load_wrds_financials",
    "register_adapter",
]
