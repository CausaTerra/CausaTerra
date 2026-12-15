"""
causaterra.analyses.presets
Registry of named table sets. A preset expands to a list of analysis entries, and its
options override the columns and settings it uses. Domain packs register their own
presets (e.g. `carbon_accounting` in `causaterra.packs.carbon_accounting.tables`).

    StudySpec(preset="carbon_accounting", preset_options={"outcomes": ["CMW"]})

A preset is any object with
    entries(options: dict | None) -> list[dict]       the analysis entries
    resolve_options(options: dict | None) -> dict     defaults + options; raises on unknown keys
"""

from __future__ import annotations

from typing import Any, Protocol


class Preset(Protocol):
    def entries(self, options: dict[str, Any] | None = None) -> list[dict[str, Any]]: ...

    def resolve_options(self, options: dict[str, Any] | None = None) -> dict[str, Any]: ...


_PRESETS: dict[str, Preset] = {}


def register_preset(name: str, preset: Preset) -> Preset:
    """Register `preset` under `name` (a module or object with `entries` and `resolve_options`)."""
    if not callable(getattr(preset, "entries", None)) or not callable(getattr(preset, "resolve_options", None)):
        raise TypeError(f"Preset {name!r} must define entries() and resolve_options().")
    if name in _PRESETS and _PRESETS[name] is not preset:
        raise ValueError(f"Preset {name!r} is already registered.")
    _PRESETS[name] = preset
    return preset


def _load_packs() -> None:
    import causaterra.packs  # noqa: F401  (packs register their presets on import)


def list_presets() -> list[str]:
    _load_packs()
    return sorted(_PRESETS)


def get_preset(name: str) -> Preset:
    _load_packs()
    try:
        return _PRESETS[name]
    except KeyError:
        raise KeyError(f"Unknown preset {name!r}; available: {sorted(_PRESETS)}") from None


def expand_preset(name: str, options: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Analysis entries for preset `name` with `options` applied."""
    return get_preset(name).entries(options)


__all__ = ["Preset", "expand_preset", "get_preset", "list_presets", "register_preset"]
