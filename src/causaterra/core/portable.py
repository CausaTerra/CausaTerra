"""
causaterra.core.portable
Rules for names and paths that come from a spec or a saved file.

A saved file holds no absolute path: a path inside the study folder is relative, one inside
the data home starts with `$CAUSATERRA_HOME/`, and any other is `<external>/<file name>`.
"""

from __future__ import annotations

import os
import re
from pathlib import Path, PureWindowsPath
from typing import Any, Sequence

HOME_TOKEN = "$CAUSATERRA_HOME"
EXTERNAL = "<external>"
_SEPARATORS = "/\\"


def plain_name(name: str) -> str:
    """
    `name` as a string, if it names a file directly inside a folder; else `ValueError`.

    Refused: an empty name, a leading `.` (hidden files, `.` and `..`), a path separator of
    either kind, and `:` (a drive letter or an NTFS stream).
    """
    text = str(name)
    if not text or text.startswith(".") or any(c in text for c in "/\\:"):
        raise ValueError(f"{text!r} is not a plain file name: no '/', '\\', ':' or leading '.' is allowed.")
    return text


def is_network_path(text: str) -> bool:
    """
    Whether the text of a recorded path could reach a server. Decided without touching the
    filesystem: on Windows, merely testing such a path contacts the server.

    On Windows every path starting with a separator counts (UNC, `\\\\?\\`, `\\??\\` and rooted
    paths without a drive letter); elsewhere, two separators.
    """
    if os.name == "nt":
        return text[:1] != "" and text[0] in _SEPARATORS
    return len(text) > 1 and text[0] in _SEPARATORS and text[1] in _SEPARATORS


def is_anchored(text: str) -> bool:
    """Absolute, rooted or drive-relative on any platform."""
    return text[:1] in ("/", "\\") or bool(PureWindowsPath(text).drive)


def portable_path(path: Path, study_dir: Path | None, data_home: Path) -> str:
    """The saved form of an absolute, resolved `path`, using the most specific folder that holds it."""
    holding = [
        (folder, prefix)
        for folder, prefix in ((study_dir, ""), (data_home, HOME_TOKEN))
        if folder is not None and path.is_relative_to(folder)
    ]
    if not holding:
        return f"{EXTERNAL}/{path.name}"
    folder, prefix = max(holding, key=lambda item: len(item[0].parts))
    relative = path.relative_to(folder).as_posix()
    if not prefix:
        return relative
    return prefix if relative == "." else f"{prefix}/{relative}"


def portable_value(value: str, study_dir: Path | None, data_home: Path) -> str:
    """
    A spec setting that may be a path. An absolute one is rewritten; a relative one is kept as
    written unless it has a `..` segment, which is followed from the study folder.
    """
    try:
        path = Path(value)
        if path.is_absolute() or value[:1] in ("/", "\\"):
            return portable_path(path.resolve(), study_dir, data_home)
        if study_dir is not None and ".." in path.parts:
            return portable_path((study_dir / path).resolve(), study_dir, data_home)
    except (OSError, ValueError):
        pass  # not usable as a path; the final sweep still removes local folders
    return value


def portable_settings(value: Any, study_dir: Path | None, data_home: Path) -> Any:
    """`portable_value` applied to every string value in a tree of settings. Keys are kept."""
    if isinstance(value, str):
        return portable_value(value, study_dir, data_home)
    if isinstance(value, dict):
        return {k: portable_settings(v, study_dir, data_home) for k, v in value.items()}
    if isinstance(value, list):
        return [portable_settings(v, study_dir, data_home) for v in value]
    return value


def local_folders(study_dir: Path | None, data_home: Path) -> list[tuple[Path, str]]:
    """The folders that no saved file may name, each with the token that replaces it."""
    return [(study_dir, "<study>"), (data_home, HOME_TOKEN), (Path.home(), "<home>")]


def _folder_pattern(folder: Path) -> re.Pattern[str]:
    # Either separator, repeated (JSON-escaped text), and only at a path boundary.
    pieces = re.split(r"[\\/]+", str(folder).rstrip(_SEPARATORS))
    body = r"[\\/]+".join(re.escape(piece) for piece in pieces)
    flags = re.IGNORECASE if os.name == "nt" else 0
    return re.compile(rf"(?<![\w\-]){body}(?![\w\-]|\.\w)", flags)


def sweep(value: Any, folders: Sequence[tuple[Path, str]]) -> Any:
    """
    `value` with every occurrence of a local folder, in any key or string, replaced by its
    token. A drive or filesystem root is not searched for.
    """
    ordered = sorted(
        ((folder, token) for folder, token in folders if folder is not None and folder.parent != folder),
        key=lambda item: len(str(item[0])),
        reverse=True,
    )
    patterns = [(_folder_pattern(folder), token) for folder, token in ordered]

    def walk(item: Any) -> Any:
        if isinstance(item, str):
            for pattern, token in patterns:
                item = pattern.sub(lambda _: token, item)
            return item
        if isinstance(item, dict):
            return {walk(k): walk(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [walk(v) for v in item]
        return item

    return walk(value)


def allowed_study_root(text: Any) -> bool:
    """
    Whether `text` is a recorded study folder, relative to the manifest's folder, in one of
    the forms `.`, `..`, `../..`, `name`, `../name` or `../../name`. A name starting with `.`
    is not allowed, so a manifest cannot make a dot folder the study folder.
    """
    if text == ".":
        return True
    if not isinstance(text, str) or "\\" in text or ":" in text:
        return False
    parts = text.split("/")
    ups = 0
    while ups < len(parts) and parts[ups] == "..":
        ups += 1
    rest = parts[ups:]
    if ups > 2 or len(rest) > 1:
        return False
    return bool(rest[0]) and not rest[0].startswith(".") if rest else ups > 0


def study_root_for(study_dir: Path | None, manifest_dir: Path) -> str | None:
    """`study_dir` as recorded in a manifest saved in `manifest_dir`, or `None` if not recordable."""
    if study_dir is None:
        return None
    try:
        relative = Path(os.path.relpath(study_dir, manifest_dir)).as_posix()
    except ValueError:  # another drive
        return None
    return relative if allowed_study_root(relative) else None
