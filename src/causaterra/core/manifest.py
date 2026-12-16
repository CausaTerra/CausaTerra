"""
causaterra.core.manifest
Reproducibility manifest tracking input SHA-256 hashes, environment metadata,
sample attrition counts, and exported artifact integrity.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import functools
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import sys
from typing import Any

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from causaterra.core.home import default_home
from causaterra.core.portable import (
    EXTERNAL,
    HOME_TOKEN,
    allowed_study_root,
    is_anchored,
    is_network_path,
    local_folders,
    portable_path,
    portable_settings,
    study_root_for,
    sweep,
)

SCHEMA_VERSION = "1.1"
READABLE_SCHEMAS = ("1.0", "1.1")
IN_MEMORY = "<in-memory-panel>"
# Options of `causaterra-run` whose value is a path.
PATH_OPTIONS = ("--config", "--panel", "--out-dir")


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


def _extras(name: str) -> list[str]:
    return importlib.metadata.distribution(name).metadata.get_all("Provides-Extra") or []


def dependency_versions(package: str = "causaterra") -> dict[str, str]:
    """
    Name and version of every installed distribution that `package` depends on, directly or
    indirectly, including its optional extras other than `dev`. Empty when `package` itself
    is not installed.
    """
    try:
        extras = frozenset(_extras(package)) - {"dev"}
    except importlib.metadata.PackageNotFoundError:
        return {}
    root = canonicalize_name(package)
    found: dict[str, str] = {}
    pending = [(root, extras)]
    seen = set(pending)
    while pending:
        name, wanted = pending.pop()
        for text in importlib.metadata.requires(name) or []:
            requirement = Requirement(text)
            marker = requirement.marker
            if marker and not any(marker.evaluate({"extra": extra}) for extra in ("", *wanted)):
                continue
            dependency = canonicalize_name(requirement.name)
            version = _pkg_version(dependency)
            if version is None:
                continue
            found[dependency] = version
            entry = (dependency, frozenset(requirement.extras))
            if entry not in seen:
                seen.add(entry)
                pending.append(entry)
    found.pop(root, None)
    return dict(sorted(found.items()))


@functools.lru_cache(maxsize=1)
def _this_environment() -> dict[str, str]:
    # Walking the metadata takes a while, and a process's installed packages do not change.
    return dependency_versions()


# Fields that must be a list of objects, or an object, wherever a manifest states them.
_RECORD_LISTS = ("input_files", "tables", "artifacts", "data_sources")
_OBJECTS = ("packages", "environment", "attrition", "deposit_verdict", "spec")


def _shape_problem(raw: Any) -> str | None:
    """Why `raw`, parsed from a file, is not laid out as a manifest; None when it is."""
    if not isinstance(raw, dict):
        return "it is not a JSON object"
    for key in _RECORD_LISTS:
        value = raw.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            return f"{key} is not a list of objects"
    for key in _OBJECTS:
        if not isinstance(raw.get(key, {}), dict):
            return f"{key} is not an object"
    if not isinstance(raw.get("command", []), list):
        return "command is not a list"
    return None


def _is_link(path: Path) -> bool:
    """Whether `path` is a symlink or a junction, without following it."""
    try:
        os.readlink(path)
    except (OSError, ValueError):
        return False
    return True


@dataclass
class RunManifest:
    """Reproducibility manifest written to `run_manifest.json`."""

    schema_version: str | None = SCHEMA_VERSION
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
    # The study folder, relative to the manifest's folder (schema 1.1).
    study_root: str | None = None
    # `causaterra-run` and the options it was given; empty for a run from Python.
    command: list[str] = field(default_factory=list)
    # Installed dependencies of CausaTerra, by name.
    environment: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Known only to the run that made the manifest; never saved.
        self._study_dir: Path | None = None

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
        study_dir: Path | None = None
        if config_path is not None:
            cp = Path(config_path).resolve()
            study_dir = cp.parent
            cfg_str = str(cp)
            if cp.exists():
                cfg_hash = sha256_file(cp)

        inputs: list[dict[str, Any]] = []
        for p in input_paths or []:
            if p.exists():
                p = p.resolve()
                study_dir = study_dir or p.parent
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
                    "path": IN_MEMORY,
                    "sha256": panel_bytes_sha256,
                    "size_bytes": None,
                }
            )

        tracked_pkgs = ["causaterra", "numpy", "pandas", "scipy", "pyarrow", "pyyaml", "matplotlib"]
        pkg_versions = {name: _pkg_version(name) for name in tracked_pkgs}

        spec = dict(spec_dict or {})
        if spec.get("config_path"):
            spec["config_path"] = str(Path(spec["config_path"]).resolve())

        manifest = cls(
            package_version=__version__,
            packages=pkg_versions,
            environment=dict(_this_environment()),
            seed=int(seed),
            bootstrap_reps=int(bootstrap_reps),
            config_path=cfg_str,
            config_sha256=cfg_hash,
            input_files=inputs,
            attrition=dict(attrition or {}),
            spec=spec,
        )
        manifest._study_dir = study_dir
        return manifest

    def record_artifacts(self, out_dir: Path) -> None:
        """Scan `out_dir` and record SHA-256 hashes and sizes of generated artifacts."""
        records: list[dict[str, Any]] = []
        for p in sorted(out_dir.iterdir()):
            if p.is_file() and p.name != "run_manifest.json" and not p.name.startswith("."):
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
        data = self.to_dict()
        if data["schema_version"] == SCHEMA_VERSION:
            data = self._portable(data, target.parent.resolve())
        target.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return target

    def _portable(self, data: dict[str, Any], manifest_dir: Path) -> dict[str, Any]:
        """`data` with no local path in it. Relative paths, as in a loaded manifest, are kept."""
        study_dir = self._study_dir
        home = default_home().expanduser().resolve()
        if study_dir is not None:
            data["study_root"] = study_root_for(study_dir, manifest_dir)

        def saved(value: Any) -> Any:
            if value and value != IN_MEMORY and Path(value).is_absolute():
                return portable_path(Path(value), study_dir, home)
            return value

        data["config_path"] = saved(data["config_path"])
        data["input_files"] = [{**item, "path": saved(item.get("path"))} for item in data["input_files"]]
        command = data["command"]
        data["command"] = [
            saved(part) if index and command[index - 1] in PATH_OPTIONS else part
            for index, part in enumerate(command)
        ]

        spec = dict(data["spec"])
        if spec.get("config_path"):
            spec["config_path"] = saved(spec["config_path"])
        for key in ("panel_path", "out_dir", "extract"):
            if key in spec:
                spec[key] = portable_settings(spec[key], study_dir, home)
        data["spec"] = spec

        return sweep(data, local_folders(study_dir, home))

    @classmethod
    def load(cls, path: str | Path) -> RunManifest:
        target = Path(path)
        if not target.exists():
            raise FileNotFoundError(f"Manifest file not found: {target}")
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except RecursionError:
            raise ValueError(f"{target.name}: the JSON is nested too deeply.") from None
        problem = _shape_problem(raw)
        if problem:
            raise ValueError(f"{target.name}: {problem}.")
        known = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        known.setdefault("schema_version", None)  # never assume one for a file that states none
        return cls(**known)

    @classmethod
    def verify(
        cls,
        manifest_path: str | Path,
        *,
        check_inputs: bool = True,
        root: str | Path | None = None,
        home: str | Path | None = None,
        panel: str | Path | None = None,
    ) -> dict[str, Any]:
        """
        Verify a saved `run_manifest.json`, which may come from someone else:
        - config and input SHA-256 hashes (`check_inputs`)
        - presence and non-emptiness of every table the run recorded
        - artifact SHA-256 integrity

        `root` is the study folder and `home` the data home that recorded paths are read
        from; `panel` names the panel file, accepted only if its hash is the recorded one.
        No computed hash is reported and no network path is followed. `refused` in the result
        is true when the manifest has an unknown schema or names something that may not be read.
        """
        mpath = Path(manifest_path)
        try:
            manifest = cls.load(mpath)
        except ValueError as exc:  # not JSON, not UTF-8, or not laid out as a manifest
            return {
                "ok": False,
                "refused": True,
                "checked_files": 0,
                "errors": [f"Refused the manifest: {exc}"],
                "warnings": [],
                "manifest_path": str(mpath),
            }
        check = _Check(mpath.parent, manifest.schema_version)

        if manifest.schema_version not in READABLE_SCHEMAS:
            check.errors.append(
                f"Unknown or missing schema_version {manifest.schema_version!r}; "
                f"this version reads {', '.join(READABLE_SCHEMAS)}."
            )
        else:
            if check_inputs:
                check.locate(manifest, root, home)
                check.config(manifest)
                check.inputs(manifest, panel)
            check.tables(manifest)
            check.artifacts(manifest)
            if not manifest.tables and not manifest.artifacts:
                check.errors.append("The manifest records no tables and no artifacts, so there is nothing to verify.")
            if manifest.spec.get("adapters"):
                check.warnings.append("The study uses adapters; adapter inputs are not recorded or checked.")

        return {
            "ok": len(check.errors) == 0,
            "refused": manifest.schema_version not in READABLE_SCHEMAS
            or any(e.startswith("Refused") for e in check.errors),
            "checked_files": check.checked,
            "errors": check.errors,
            "warnings": check.warnings,
            "manifest_path": str(mpath),
        }


class _Check:
    """One verification: what was read, what failed, and what could not be checked."""

    def __init__(self, out_dir: Path, schema: str | None) -> None:
        self.out_dir = out_dir
        self.schema = schema
        self.study_dir: Path | None = None
        self.home: Path | None = None
        self.checked = 0
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def locate(self, manifest: RunManifest, root: str | Path | None, home: str | Path | None) -> None:
        """The folders a 1.1 manifest's config and inputs may be read from."""
        if self.schema == "1.0":
            return
        self.home = Path(home if home is not None else default_home()).expanduser().resolve()
        if root is not None:
            self.study_dir = Path(root).resolve()
        elif manifest.study_root is not None:
            folder = None
            if allowed_study_root(manifest.study_root):
                folder = Path(os.path.normpath(self.out_dir.resolve() / manifest.study_root))
            # Only a named last part can be a link: `resolve` has followed the rest. A run
            # records a resolved folder, so it never records one.
            if folder is None:
                why = ""
            elif manifest.study_root.split("/")[-1] not in (".", "..") and _is_link(folder):
                why = " (it is a link)"
            else:
                self.study_dir = folder.resolve()
                return
            self.errors.append(
                f"Refused the recorded study_root {manifest.study_root!r}{why}; name the study folder with --root."
            )

    def _find(self, text: Any, label: str) -> tuple[Path | None, str | None]:
        """
        `(path, None)` for a recorded path that may be read, `(None, reason)` for one that
        cannot be located, and `(None, None)` after recording a refusal.
        """
        if not isinstance(text, str):
            self.errors.append(f"Refused {label}: it is not text.")
            return None, None
        if is_network_path(text):
            self.errors.append(f"Refused {label} {text!r}: a network path, or one without a drive letter.")
            return None, None
        try:
            if self.schema == "1.0":
                path = Path(text)
                if path.resolve().name.startswith("."):
                    self.errors.append(f"Refused {label} {text!r}: a dot file.")
                    return None, None
                return path, None
            return self._find_portable(text, label)
        except (OSError, ValueError):
            self.errors.append(f"Refused {label} {text!r}: not a usable path.")
            return None, None

    def _find_portable(self, text: str, label: str) -> tuple[Path | None, str | None]:
        if text.startswith(f"{EXTERNAL}/"):
            return None, "it was outside the study folder and data home"
        if text.startswith(f"{HOME_TOKEN}/"):
            base, relative = self.home, text[len(HOME_TOKEN) + 1:]
        else:
            base, relative = self.study_dir, text
        if is_anchored(relative):
            self.errors.append(f"Refused {label} {text!r}: an absolute path.")
            return None, None
        if base is None:
            return None, "the study folder is not known; pass --root"
        resolved = (base / relative).resolve()
        for folder in (self.study_dir, self.home):
            if folder is None or not resolved.is_relative_to(folder):
                continue
            if not any(part.startswith(".") for part in resolved.relative_to(folder).parts):
                return resolved, None
        self.errors.append(f"Refused {label} {text!r}: outside the study folder and data home, or a dot file.")
        return None, None

    def _digest(self, path: Path, label: str) -> str | None:
        try:
            digest = sha256_file(path)
        except OSError:
            self.errors.append(f"Could not read {label}.")
            return None
        self.checked += 1
        return digest

    def config(self, manifest: RunManifest) -> None:
        text = manifest.config_path
        if not text:
            if manifest.config_sha256:
                self.warnings.append("Config not checked: a hash was recorded without a path.")
            return
        path, reason = self._find(text, "config path")
        if path is not None and not manifest.config_sha256:
            self.warnings.append(f"Config not checked: {text} (no hash was recorded).")
            return
        if reason:
            self.warnings.append(f"Config not checked: {text} ({reason}).")
        if path is None:
            return
        if not path.is_file():  # never open a device
            self.warnings.append(f"Config path not found on disk: {Path(text)}")
            return
        actual = self._digest(path, f"config {text}")
        if actual and actual != manifest.config_sha256:
            self.errors.append(f"Config hash mismatch for {Path(text)}: the file differs from the recorded one.")

    def inputs(self, manifest: RunManifest, panel: str | Path | None) -> None:
        records = list(manifest.input_files)
        if panel is not None:
            # The verifier chose this file, so the rules for recorded paths do not apply.
            if not records:
                self.errors.append("--panel was given, but the manifest records no input.")
            else:
                path = Path(panel)
                if not path.is_file():
                    self.errors.append(f"--panel file not found: {path}")
                else:
                    actual = self._digest(path, "the --panel file")
                    if actual and actual != records[0].get("sha256"):
                        self.errors.append(f"Input SHA-256 mismatch for {path}: it is not the recorded panel.")
                records = records[1:]

        for record in records:
            text = record.get("path", "")
            if text == IN_MEMORY:
                self.warnings.append("Input not checked: the panel was passed in memory.")
                continue
            if not text:
                self.warnings.append("Input not checked: no path was recorded.")
                continue
            path, reason = self._find(text, "input path")
            if reason:
                self.warnings.append(f"Input not checked: {text} ({reason}).")
            if path is None:
                continue
            if not path.is_file():  # never open a device
                self.errors.append(f"Recorded input file missing: {Path(text)}")
                continue
            actual = self._digest(path, f"input {text}")
            if actual and actual != record.get("sha256"):
                self.errors.append(f"Input SHA-256 mismatch for {Path(text)}: the file differs from the recorded one.")

    def _output(self, name: Any, suffix: str = "") -> Path | None:
        """A recorded table or artifact, which must be a file directly in the manifest's folder."""
        refused = (
            not isinstance(name, str)
            or name in ("", ".", "..")
            or any(c in name for c in "/\\:")
        )
        if not refused:
            path = self.out_dir / f"{name}{suffix}"
            try:
                resolved = path.resolve()
                refused = not resolved.is_relative_to(self.out_dir.resolve()) or any(
                    n.lower() == ".env" or (self.schema != "1.0" and n.startswith("."))
                    for n in (path.name, resolved.name)
                )
            except (OSError, ValueError):
                refused = True
        if refused:
            self.errors.append(f"Refused output name {name!r}: not a plain file in the manifest's folder.")
            return None
        return path

    def tables(self, manifest: RunManifest) -> None:
        """Every table the run recorded must exist and be non-empty."""
        for record in manifest.tables:
            path = self._output(record.get("name"), ".csv")
            if path is None:
                continue
            if not path.is_file():
                self.errors.append(f"Missing recorded table: {path.name}")
            elif path.stat().st_size == 0:
                self.errors.append(f"Empty recorded table: {path.name}")
            else:
                self.checked += 1
        if not manifest.tables:
            self.warnings.append("Manifest records no tables.")

    def artifacts(self, manifest: RunManifest) -> None:
        for record in manifest.artifacts:
            path = self._output(record.get("name"))
            if path is None:
                continue
            if not path.is_file():  # never open a device
                self.errors.append(f"Recorded artifact missing: {record['name']}")
                continue
            actual = self._digest(path, f"artifact {record['name']}")
            if actual and actual != record.get("sha256"):
                self.errors.append(
                    f"Artifact SHA-256 mismatch for {record['name']}: the file differs from the recorded one."
                )
