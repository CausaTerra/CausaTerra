"""
causaterra.core
Core declarative specification, study orchestrator, and reproducibility manifest.
"""

from causaterra.core.manifest import RunManifest
from causaterra.core.regime import RegimeRule, code_regime
from causaterra.core.spec import StudySpec
from causaterra.core.study import Study, StudyResult

__all__ = ["RegimeRule", "RunManifest", "Study", "StudyResult", "StudySpec", "code_regime"]
