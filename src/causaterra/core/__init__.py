"""
causaterra.core
Core declarative specification, study orchestrator, and reproducibility manifest.
"""

from causaterra.core.manifest import RunManifest
from causaterra.core.spec import StudySpec
from causaterra.core.study import Study, StudyResult

__all__ = ["RunManifest", "Study", "StudyResult", "StudySpec"]
