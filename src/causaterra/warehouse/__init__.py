"""
causaterra.warehouse
CausaTerra's data warehouse: fetch free and open sources into a data home outside the
repository, build normalized tables, and let each study extract the panel it needs into
its own folder.

    causaterra-ingest  [--home DIR] [--sources a,b] [--refresh] [--offline]
    causaterra-extract --config study.yaml [--home DIR]
"""

from causaterra.warehouse.extract import extract_panel
from causaterra.warehouse.home import ENV_VAR, DataHome
from causaterra.warehouse.sources import (
    Source,
    SourceUnavailable,
    build_order,
    get_source,
    ingest,
    list_sources,
    register_source,
)

__all__ = [
    "ENV_VAR",
    "DataHome",
    "Source",
    "SourceUnavailable",
    "build_order",
    "extract_panel",
    "get_source",
    "ingest",
    "list_sources",
    "register_source",
]
