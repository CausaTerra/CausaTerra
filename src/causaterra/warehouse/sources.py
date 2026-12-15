"""
causaterra.warehouse.sources
Registry of data sources. A source fetches from a free or open-access provider into
`<home>/raw/<name>/` (network; skipped when already fetched unless refreshed) and builds
normalized tables into `<home>/processed/` (offline, reproducible from raw).

Keeping the raw download separate from the build means a processed table can always be
rebuilt and checked from what was actually received, and the catalog records both.

    @register_source
    class Ember(Source):
        name = "ember_grid_intensity"
        provider = "Ember yearly electricity data (CC BY 4.0)"
        outputs = ("ember_grid_intensity.csv",)

        def fetch(self, home, refresh=False): ...
        def build(self, home): ...
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar

from causaterra.warehouse.home import DataHome


class SourceUnavailable(RuntimeError):
    """A source cannot run (e.g. a missing credential or reference file); other sources go on."""


class Source:
    name: ClassVar[str] = ""
    provider: ClassVar[str] = ""  # who publishes the data, and its terms
    outputs: ClassVar[tuple[str, ...]] = ()  # processed file names
    depends_on: ClassVar[tuple[str, ...]] = ()  # sources whose processed tables `build` reads
    credentials: ClassVar[tuple[str, ...]] = ()  # names looked up with DataHome.credential

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        """Download into home.raw(self.name); return the raw files. Default: nothing to fetch."""
        return []

    def build(self, home: DataHome) -> list[Path]:
        """Write the processed tables from raw files; return the files written."""
        raise NotImplementedError

    def require(self, home: DataHome) -> dict[str, str]:
        values = {name: home.credential(name) for name in self.credentials}
        missing = [k for k, v in values.items() if not v]
        if missing:
            raise SourceUnavailable(f"{self.name}: set {missing} in the environment or {home.root / '.env'}")
        return values


_SOURCES: dict[str, type[Source]] = {}


def register_source(cls: type[Source]) -> type[Source]:
    if not cls.name:
        raise ValueError(f"{cls.__name__} needs a name")
    if cls.name in _SOURCES and _SOURCES[cls.name] is not cls:
        raise ValueError(f"Source {cls.name!r} is already registered")
    _SOURCES[cls.name] = cls
    return cls


def _load() -> None:
    import causaterra.packs  # noqa: F401  (packs register their sources on import)


def list_sources() -> list[str]:
    _load()
    return sorted(_SOURCES)


def get_source(name: str) -> Source:
    _load()
    try:
        return _SOURCES[name]()
    except KeyError:
        raise KeyError(f"Unknown source {name!r}; available: {sorted(_SOURCES)}") from None


def build_order(names: Iterable[str]) -> list[str]:
    """`names` plus their dependencies, dependencies first."""
    _load()
    order: list[str] = []
    seen: set[str] = set()

    def visit(n: str, path: tuple[str, ...]) -> None:
        if n in path:
            raise ValueError(f"Dependency cycle: {' -> '.join((*path, n))}")
        if n in seen:
            return
        for dep in get_source(n).depends_on:
            visit(dep, (*path, n))
        seen.add(n)
        order.append(n)

    for n in names:
        visit(n, ())
    return order


def ingest(home: DataHome, names: Iterable[str] | None = None, *, refresh: bool = False, fetch: bool = True) -> dict[str, str]:
    """Fetch (unless `fetch=False`) and build each source in dependency order; return status per source."""
    status: dict[str, str] = {}
    for name in build_order(names if names is not None else list_sources()):
        src = get_source(name)
        if any(status.get(d, "ok") != "ok" for d in src.depends_on):
            status[name] = "skipped: a dependency failed"
            continue
        try:
            if fetch:
                raw = src.fetch(home, refresh=refresh)
                if raw:
                    home.record(name, "fetch", raw, provider=src.provider)
            written = src.build(home)
            home.record(name, "build", written)
            status[name] = "ok"
        except SourceUnavailable as exc:
            status[name] = f"unavailable: {exc}"
    return status


__all__ = ["Source", "SourceUnavailable", "build_order", "get_source", "ingest", "list_sources", "register_source"]
