"""
causaterra.plugins
Extensible adapter architecture and plugin registry.
"""

from causaterra.plugins.base import BaseDataAdapter
from causaterra.plugins.free_sources import (
    FREDSyntheticOASAdapter,
    GDELTControversyAdapter,
    PublicEnforcementAdapter,
    SBTiTargetsAdapter,
    YFinanceEarningsHistoryAdapter,
)
from causaterra.plugins.overlay import load_adapter_overlays
from causaterra.plugins.registry import (
    get_adapter,
    list_adapters,
    load_entry_point_adapters,
    register_adapter,
)

__all__ = [
    "BaseDataAdapter",
    "FREDSyntheticOASAdapter",
    "GDELTControversyAdapter",
    "PublicEnforcementAdapter",
    "SBTiTargetsAdapter",
    "YFinanceEarningsHistoryAdapter",
    "get_adapter",
    "list_adapters",
    "load_adapter_overlays",
    "load_entry_point_adapters",
    "register_adapter",
]
