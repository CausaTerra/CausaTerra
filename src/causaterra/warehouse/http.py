"""
causaterra.warehouse.http
Polite HTTP helpers for sources: an identifying user agent, timeouts, and downloads that
skip files already present (unless refreshed) and never leave partial files behind.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


def user_agent() -> str:
    from causaterra import __version__

    return f"CausaTerra/{__version__} (open research data fetcher)"


def get_json(url: str, *, timeout: float = 30, headers: dict[str, str] | None = None) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent(), **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


_CREDENTIAL_HEADERS = {"authorization", "x-api-token", "apikey", "ocp-apim-subscription-key"}


class _DropAuthOnCrossHostRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward credentials to a different host (e.g. a pre-signed storage URL after an API redirect)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            for name in [h for h in new.headers if h.lower() in _CREDENTIAL_HEADERS]:
                del new.headers[name]
            for name in [h for h in new.unredirected_hdrs if h.lower() in _CREDENTIAL_HEADERS]:
                del new.unredirected_hdrs[name]
        return new


def get_bytes(url: str, *, timeout: float = 60, headers: dict[str, str] | None = None) -> bytes:
    """Raw response body, so a source can store exactly what the provider sent."""
    req = urllib.request.Request(url, headers={"User-Agent": user_agent(), **(headers or {})})
    opener = urllib.request.build_opener(_DropAuthOnCrossHostRedirect)
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def get_with_headers(url: str, *, timeout: float = 60, headers: dict[str, str] | None = None) -> tuple[bytes, dict[str, str]]:
    """Body and lower-cased response headers, e.g. for a `Content-Range` total."""
    req = urllib.request.Request(url, headers={"User-Agent": user_agent(), **(headers or {})})
    opener = urllib.request.build_opener(_DropAuthOnCrossHostRedirect)
    with opener.open(req, timeout=timeout) as resp:
        return resp.read(), {k.lower(): v for k, v in resp.headers.items()}


def post_form(url: str, fields: dict[str, str], *, timeout: float = 30, headers: dict[str, str] | None = None) -> Any:
    """POST `application/x-www-form-urlencoded` (e.g. an OAuth2 password login) and parse the JSON answer."""
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(fields).encode("utf-8"),
        headers={"User-Agent": user_agent(), "Content-Type": "application/x-www-form-urlencoded", **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_json(
    url: str, payload: Any, *, timeout: float = 30, headers: dict[str, str] | None = None
) -> Any:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"User-Agent": user_agent(), "Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download(url: str, dest: Path, *, min_bytes: int = 1, refresh: bool = False, timeout: float = 120) -> Path:
    """Download `url` to `dest` unless a file of at least `min_bytes` is already there."""
    if not refresh and dest.exists() and dest.stat().st_size >= min_bytes:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": user_agent()})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as fh:
        while chunk := resp.read(1 << 20):
            fh.write(chunk)
    tmp.replace(dest)
    return dest


__all__ = ["download", "get_bytes", "get_json", "get_with_headers", "post_form", "post_json", "user_agent"]
