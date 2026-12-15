"""
causaterra.plugins.registry
Adapter registry with decorator registration and importlib.metadata entry-point discovery.
"""

from __future__ import annotations

import importlib.metadata
from typing import Any, Callable, TypeVar

from causaterra.plugins.base import BaseDataAdapter

TAdapter = TypeVar("TAdapter", bound=BaseDataAdapter)

_ADAPTER_REGISTRY: dict[str, type[BaseDataAdapter]] = {}
_ENTRY_POINTS_LOADED: bool = False


def register_adapter(name: str) -> Callable[[type[TAdapter]], type[TAdapter]]:
    """Class decorator that registers a BaseDataAdapter subclass under `name`."""
    key = name.strip().lower()
    if not key:
        raise ValueError("Adapter name must be a non-empty string.")

    def _decorator(cls: type[TAdapter]) -> type[TAdapter]:
        if not isinstance(cls, type) or not issubclass(cls, BaseDataAdapter):
            raise TypeError(f"@register_adapter('{name}') requires a BaseDataAdapter subclass.")
        cls.name = key
        _ADAPTER_REGISTRY[key] = cls
        return cls

    return _decorator


def load_entry_point_adapters(*, force: bool = False) -> None:
    """Discover and register external adapters via `causaterra.adapters` entry points."""
    global _ENTRY_POINTS_LOADED
    if _ENTRY_POINTS_LOADED and not force:
        return
    eps = importlib.metadata.entry_points(group="causaterra.adapters")
    for ep in eps:
        try:
            loaded = ep.load()
            if isinstance(loaded, type) and issubclass(loaded, BaseDataAdapter):
                key = ep.name.strip().lower()
                loaded.name = key
                _ADAPTER_REGISTRY.setdefault(key, loaded)
        except Exception:
            # Never crash core imports if an optional third-party plugin fails to load
            continue
    _ENTRY_POINTS_LOADED = True


def _ensure_builtin_and_entrypoints() -> None:
    # Import builtin & free_sources adapters lazily to avoid circular imports
    import causaterra.plugins.builtin  # noqa: F401
    import causaterra.plugins.free_sources  # noqa: F401

    load_entry_point_adapters()


def get_adapter(name: str, **init_kwargs: Any) -> BaseDataAdapter:
    """Instantiate a registered adapter by name."""
    _ensure_builtin_and_entrypoints()
    key = name.strip().lower()
    if key not in _ADAPTER_REGISTRY:
        available = ", ".join(sorted(_ADAPTER_REGISTRY))
        raise KeyError(f"Unknown adapter '{name}'. Available adapters: [{available}]")
    return _ADAPTER_REGISTRY[key](**init_kwargs)


def list_adapters() -> list[str]:
    """Return sorted list of all registered adapter names."""
    _ensure_builtin_and_entrypoints()
    return sorted(_ADAPTER_REGISTRY)
