"""
causaterra.packs.carbon_accounting
Carbon-accounting pack: metrics (carbon measurement wedge, ln_Assets) and the
`carbon_accounting` table set (`tables.py`), registered as a preset.
"""

from causaterra.analyses.presets import register_preset
from causaterra.packs.carbon_accounting import tables
from causaterra.packs.carbon_accounting.metrics import compute_cmw, compute_ln_assets, compute_measurement_wedge

register_preset("carbon_accounting", tables)

__all__ = ["compute_cmw", "compute_ln_assets", "compute_measurement_wedge", "tables"]
