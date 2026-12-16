"""
causaterra.warehouse.sources
Registry of data sources. A source fetches from a free or open-access provider into
`<home>/raw/<name>/` (network; skipped when already fetched unless refreshed) and builds
normalized tables into `<home>/processed/` or `<home>/entities/` (offline, reproducible
from raw).

Every source declares its `DataMeta` contract (`pillar`, `unit_key`, `frequency`,
`licence`, `attribution`, `redistribution`, and `tier`: `"bulk"` for global registries/APIs
or `"scoped"` for non-API PDF/exchange crawlers requiring `--universe`).
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar

import pandas as pd

from causaterra.core.licence import DataMeta
from causaterra.warehouse.home import DataHome, read_table_file


class SourceUnavailable(RuntimeError):
    """A source cannot run (e.g. a missing credential, reference file, or scoped universe); other sources go on."""


class Source:
    name: ClassVar[str] = ""
    provider: ClassVar[str] = ""  # who publishes the data, and its terms
    pillar: ClassVar[tuple[str, ...]] = ("general",)
    unit_key: ClassVar[str] = "firm"
    frequency: ClassVar[str] = "year"
    licence: ClassVar[str] = "unspecified"
    attribution: ClassVar[str] = ""
    redistribution: ClassVar[str] = "open"  # "open" | "fetch_only" | "proprietary"
    tier: ClassVar[str] = "bulk"  # "bulk" (Tier A global) | "scoped" (Tier B target-universe only)
    outputs: ClassVar[tuple[str, ...]] = ()  # processed file names
    depends_on: ClassVar[tuple[str, ...]] = ()  # sources whose processed tables `build` reads
    credentials: ClassVar[tuple[str, ...]] = ()  # names looked up with DataHome.credential

    _target_universe: pd.DataFrame | None = None

    @property
    def meta(self) -> DataMeta:
        return DataMeta(
            name=self.name,
            provider=self.provider,
            pillar=self.pillar,
            unit_key=self.unit_key,
            frequency=self.frequency,
            licence=self.licence,
            attribution=self.attribution or self.provider,
            redistribution=self.redistribution,
            tier=self.tier,
        )

    def target_universe(self, home: DataHome | None = None) -> pd.DataFrame | None:
        """
        Return the study target universe passed via `ingest(..., universe=...)` (required for
        `tier == 'scoped'` crawlers), else the DataHome firm spine if present.
        """
        if self._target_universe is not None:
            return self._target_universe
        if home is not None:
            try:
                return home.read_entity("firms")
            except FileNotFoundError:
                return None
        return None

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
    # Validate DataMeta declaration at registration time
    _ = cls().meta
    if cls.name in _SOURCES and _SOURCES[cls.name] is not cls:
        raise ValueError(f"Source {cls.name!r} is already registered")
    _SOURCES[cls.name] = cls
    return cls


def _load() -> None:
    import causaterra.packs  # noqa: F401  (packs register their sources on import)
    import causaterra.warehouse.spine  # noqa: F401  (shared entity-spine sources)
    import causaterra.warehouse.wikidata  # noqa: F401
    import causaterra.warehouse.filings  # noqa: F401
    import causaterra.warehouse.simfin  # noqa: F401
    import causaterra.warehouse.edinet  # noqa: F401
    import causaterra.warehouse.wikirate  # noqa: F401
    import causaterra.warehouse.nzdpu  # noqa: F401
    import causaterra.warehouse.osi  # noqa: F401
    import causaterra.warehouse.fred_rates  # noqa: F401
    import causaterra.warehouse.ember  # noqa: F401
    import causaterra.warehouse.nger  # noqa: F401
    import causaterra.warehouse.climate_trace  # noqa: F401
    import causaterra.warehouse.yfinance_financials  # noqa: F401
    import causaterra.warehouse.dart  # noqa: F401
    import causaterra.warehouse.brreg  # noqa: F401
    import causaterra.warehouse.report_links  # noqa: F401
    import causaterra.warehouse.cvm  # noqa: F401


def list_sources() -> list[str]:
    _load()
    return sorted(_SOURCES)


def get_source(name: str) -> Source:
    _load()
    try:
        return _SOURCES[name]()
    except KeyError:
        raise KeyError(f"Unknown source {name!r}; available: {sorted(_SOURCES)}") from None


def source_for_output(filename: str) -> Source | None:
    """Find the registered `Source` that produces `filename` (matching exact name or stem across .csv/.parquet)."""
    _load()
    target_name = Path(filename).name
    target_stem = Path(filename).stem
    for cls in _SOURCES.values():
        for out in cls.outputs:
            if out == target_name or Path(out).stem == target_stem:
                return cls()
    return None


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


def _load_universe_arg(universe: str | Path | pd.DataFrame | None) -> pd.DataFrame | None:
    if universe is None:
        return None
    if isinstance(universe, pd.DataFrame):
        return universe.copy()
    p = Path(universe)
    if not p.exists():
        raise FileNotFoundError(f"Scoped target universe file not found: {p}")
    return read_table_file(p)


def ingest(
    home: DataHome,
    names: Iterable[str] | None = None,
    *,
    refresh: bool = False,
    fetch: bool = True,
    universe: str | Path | pd.DataFrame | None = None,
) -> dict[str, str]:
    """
    Fetch (unless `fetch=False`) and build each source in dependency order; return status per source.

    `tier == 'scoped'` (Tier B non-API PDF/exchange discovery crawlers) require `universe` when
    fetching; during a full-warehouse `ingest(home)` with `names=None` and `universe=None`, scoped
    sources are skipped cleanly so bulk (Tier A) ingestion never stalls on unscoped PDF crawls.
    """
    explicit = names is not None
    uni_df = _load_universe_arg(universe)
    status: dict[str, str] = {}
    for name in build_order(names if explicit else list_sources()):
        src = get_source(name)
        src._target_universe = uni_df
        if any(status.get(d, "ok") != "ok" for d in src.depends_on):
            status[name] = "skipped: a dependency failed"
            continue
        if src.tier == "scoped" and fetch and uni_df is None:
            if explicit:
                status[name] = f"unavailable: {name} is a scoped (Tier B) source; pass --universe <file>"
            else:
                status[name] = "skipped: scoped source requires --universe"
            continue
        try:
            if fetch:
                raw = src.fetch(home, refresh=refresh)
                if raw:
                    home.record(name, "fetch", raw, provider=src.provider, meta=src.meta.to_dict())
            written = src.build(home)
            home.record(name, "build", written, meta=src.meta.to_dict())
            status[name] = "ok"
        except SourceUnavailable as exc:
            status[name] = f"unavailable: {exc}"
    return status


__all__ = [
    "Source",
    "SourceUnavailable",
    "build_order",
    "get_source",
    "ingest",
    "list_sources",
    "register_source",
    "source_for_output",
]
