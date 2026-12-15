"""
causaterra.core.manifest
Reproducibility manifest tracking input SHA-256 hashes, environment metadata,
sample attrition counts, and exported artifact integrity.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import sys
from typing import Any

def sha256_file(path: Path) -> str:
    """Compute hex-encoded SHA-256 digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    """Compute hex-encoded SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def _pkg_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


@dataclass
class RunManifest:
    """Reproducibility manifest written to `run_manifest.json`."""

    schema_version: str = "1.0"
    package_version: str = "0.1.0"
    created_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    python_version: str = field(default_factory=lambda: sys.version.split()[0])
    platform: str = field(default_factory=platform.platform)
    packages: dict[str, str | None] = field(default_factory=dict)
    seed: int = 42
    bootstrap_reps: int = 999
    config_path: str | None = None
    config_sha256: str | None = None
    input_files: list[dict[str, Any]] = field(default_factory=list)
    attrition: dict[str, Any] = field(default_factory=dict)
    # Tables the run wrote, in order: [{"name": ..., "analysis": ...}]
    tables: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    data_sources: list[dict[str, Any]] = field(default_factory=list)
    deposit_verdict: dict[str, Any] = field(default_factory=dict)
    spec: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        seed: int,
        bootstrap_reps: int,
        config_path: str | Path | None = None,
        input_paths: list[Path] | None = None,
        panel_bytes_sha256: str | None = None,
        attrition: dict[str, Any] | None = None,
        spec_dict: dict[str, Any] | None = None,
    ) -> RunManifest:
        """Construct a RunManifest capturing current environment and input hashes."""
        from causaterra import __version__

        cfg_str: str | None = None
        cfg_hash: str | None = None
        if config_path is not None:
            cp = Path(config_path)
            cfg_str = str(cp)
            if cp.exists():
                cfg_hash = sha256_file(cp)

        inputs: list[dict[str, Any]] = []
        for p in input_paths or []:
            if p.exists():
                inputs.append(
                    {
                        "path": str(p),
                        "sha256": sha256_file(p),
                        "size_bytes": p.stat().st_size,
                    }
                )
        if not inputs and panel_bytes_sha256 is not None:
            inputs.append(
                {
                    "path": "<in-memory-panel>",
                    "sha256": panel_bytes_sha256,
                    "size_bytes": None,
                }
            )

        tracked_pkgs = ["causaterra", "numpy", "pandas", "scipy", "pyarrow", "pyyaml", "matplotlib"]
        pkg_versions = {name: _pkg_version(name) for name in tracked_pkgs}

        return cls(
            package_version=__version__,
            packages=pkg_versions,
            seed=int(seed),
            bootstrap_reps=int(bootstrap_reps),
            config_path=cfg_str,
            config_sha256=cfg_hash,
            input_files=inputs,
            attrition=dict(attrition or {}),
            spec=dict(spec_dict or {}),
        )

    def record_artifacts(self, out_dir: Path) -> None:
        """Scan `out_dir` and record SHA-256 hashes and sizes of generated artifacts."""
        records: list[dict[str, Any]] = []
        for p in sorted(out_dir.iterdir()):
            if p.is_file() and p.name != "run_manifest.json":
                records.append(
                    {
                        "name": p.name,
                        "sha256": sha256_file(p),
                        "size_bytes": p.stat().st_size,
                    }
                )
        self.artifacts = records

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: str | Path) -> RunManifest:
        target = Path(path)
        if not target.exists():
            raise FileNotFoundError(f"Manifest file not found: {target}")
        raw = json.loads(target.read_text(encoding="utf-8"))
        known = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    @classmethod
    def verify(cls, manifest_path: str | Path, *, check_inputs: bool = True) -> dict[str, Any]:
        """
        Verify a saved `run_manifest.json` against files on disk:
        - Config and input dataset SHA-256 hashes (when present on disk)
        - Presence and non-emptiness of every table the run recorded
        - Artifact SHA-256 integrity
        """
        mpath = Path(manifest_path)
        manifest = cls.load(mpath)
        out_dir = mpath.parent
        errors: list[str] = []
        warnings: list[str] = []
        checked = 0

        if check_inputs and manifest.config_path:
            cp = Path(manifest.config_path)
            if cp.exists():
                checked += 1
                actual = sha256_file(cp)
                if manifest.config_sha256 and actual != manifest.config_sha256:
                    errors.append(
                        f"Config hash mismatch for {cp}: expected {manifest.config_sha256}, got {actual}"
                    )
            else:
                warnings.append(f"Config path not found on disk: {cp}")

        if check_inputs:
            for inp in manifest.input_files:
                ipath = inp.get("path", "")
                if not ipath or ipath == "<in-memory-panel>":
                    continue
                p = Path(ipath)
                if not p.exists():
                    errors.append(f"Recorded input file missing: {p}")
                    continue
                checked += 1
                actual = sha256_file(p)
                if actual != inp.get("sha256"):
                    errors.append(
                        f"Input SHA-256 mismatch for {p}: expected {inp.get('sha256')}, got {actual}"
                    )

        # Every table the run recorded must exist and be non-empty
        for rec in manifest.tables:
            csv_file = out_dir / f"{rec['name']}.csv"
            if not csv_file.exists():
                errors.append(f"Missing recorded table: {csv_file.name}")
            elif csv_file.stat().st_size == 0:
                errors.append(f"Empty recorded table: {csv_file.name}")
            else:
                checked += 1
        if not manifest.tables:
            warnings.append("Manifest records no tables.")

        # Verify recorded artifact hashes
        for art in manifest.artifacts:
            ap = out_dir / art["name"]
            if not ap.exists():
                errors.append(f"Recorded artifact missing: {art['name']}")
                continue
            checked += 1
            actual = sha256_file(ap)
            if actual != art.get("sha256"):
                errors.append(
                    f"Artifact SHA-256 mismatch for {art['name']}: expected {art.get('sha256')}, got {actual}"
                )

        return {
            "ok": len(errors) == 0,
            "checked_files": checked,
            "errors": errors,
            "warnings": warnings,
            "manifest_path": str(mpath),
        }
