"""
causaterra.core.portable
Rules for names and paths that come from a spec or a saved file.
"""

from __future__ import annotations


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
