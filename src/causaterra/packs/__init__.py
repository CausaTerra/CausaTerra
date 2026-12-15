"""
causaterra.packs
Domain packs: field-specific metrics (registered in `causaterra.core.metrics`) and table
sets (registered as presets in `causaterra.analyses.presets`). Importing this package
registers every built-in pack. Packs hold definitions only; study data never lives here.

- carbon_accounting: carbon measurement wedge, disclosure, assurance, market outcomes;
                     `carbon_accounting` table set
- climate:    physical and transition climate risk (planned)
- greenops:   cloud / software / AI operational carbon (planned)
- lcsa:       E-LCA, LCC, S-LCA and composite indicators (planned)
"""

from causaterra.packs import carbon_accounting, climate, greenops, lcsa  # noqa: F401

__all__ = ["carbon_accounting", "climate", "greenops", "lcsa"]
