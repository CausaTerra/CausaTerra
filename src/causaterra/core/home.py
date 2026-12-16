"""
causaterra.core.home
Where the data home is. It lives in `core` so that saved paths can be made relative to it.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_VAR = "CAUSATERRA_HOME"
_REPO_ROOT = Path(__file__).resolve().parents[3]  # src/causaterra/core/home.py -> repository


def default_home() -> Path:
    """`$CAUSATERRA_HOME`, else `<repository>/data` in a source checkout, else `~/.causaterra`."""
    if os.environ.get(ENV_VAR):
        return Path(os.environ[ENV_VAR])
    if (_REPO_ROOT / "pyproject.toml").exists() and (_REPO_ROOT / "src" / "causaterra").is_dir():
        return _REPO_ROOT / "data"
    return Path.home() / ".causaterra"
