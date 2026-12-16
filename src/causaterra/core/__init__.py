"""
causaterra.core
Core declarative specification, study orchestrator, and reproducibility manifest.
"""

from causaterra.core.keys import (
    ENTITY_TABLES,
    EntityCrosswalk,
    RollupRule,
    normalize_time_key,
    preserve_string_identifiers,
    rollup_panel,
)
from causaterra.core.licence import (
    DataMeta,
    evaluate_deposit_verdict,
    split_public_deposit,
    verify_public_deposit,
)
from causaterra.core.manifest import RunManifest
from causaterra.core.regime import RegimeRule, code_regime
from causaterra.core.spec import DesignSpec, StudySpec
from causaterra.core.study import Study, StudyResult
from causaterra.core.units import UnitError, convert_units

__all__ = [
    "DataMeta",
    "DesignSpec",
    "ENTITY_TABLES",
    "EntityCrosswalk",
    "RegimeRule",
    "RollupRule",
    "RunManifest",
    "Study",
    "StudyResult",
    "StudySpec",
    "code_regime",
    "evaluate_deposit_verdict",
    "normalize_time_key",
    "preserve_string_identifiers",
    "rollup_panel",
    "UnitError",
    "convert_units",
    "split_public_deposit",
    "verify_public_deposit",
]
