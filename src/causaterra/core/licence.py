"""
causaterra.core.licence
Data licence metadata (`DataMeta`), three-tier Zenodo/Dataverse redistribution verdicts
(`open` | `fetch_only` | `proprietary`), and public replication bundle column splitting.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

VALID_REDISTRIBUTION = frozenset({"open", "fetch_only", "proprietary"})
VALID_SOURCE_TIERS = frozenset({"bulk", "scoped", "local"})


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _series_sha256(series: pd.Series) -> str:
    """Canonical SHA-256 of a single DataFrame column (name + values as UTF-8 CSV)."""
    payload = series.to_frame().to_csv(index=False, lineterminator="\n").encode("utf-8")
    return _sha256_bytes(payload)


def _frame_sha256(df: pd.DataFrame) -> str:
    payload = df.to_csv(index=False, lineterminator="\n").encode("utf-8")
    return _sha256_bytes(payload)


@dataclass(frozen=True)
class DataMeta:
    """
    Standard metadata and licence contract shared by `warehouse.Source` and
    `plugins.BaseDataAdapter`.
    """

    name: str
    provider: str = ""
    pillar: tuple[str, ...] = ("general",)
    unit_key: str = "firm"
    frequency: str = "year"
    licence: str = "unspecified"
    attribution: str = ""
    redistribution: str = "open"
    tier: str = "bulk"

    def __post_init__(self) -> None:
        if self.redistribution not in VALID_REDISTRIBUTION:
            raise ValueError(
                f"DataMeta({self.name!r}).redistribution must be one of {sorted(VALID_REDISTRIBUTION)}, "
                f"got {self.redistribution!r}."
            )
        if self.tier not in VALID_SOURCE_TIERS:
            raise ValueError(
                f"DataMeta({self.name!r}).tier must be one of {sorted(VALID_SOURCE_TIERS)}, "
                f"got {self.tier!r}."
            )
        if isinstance(self.pillar, str):
            object.__setattr__(self, "pillar", (self.pillar,))
        else:
            object.__setattr__(self, "pillar", tuple(self.pillar))

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["pillar"] = list(self.pillar)
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DataMeta:
        return cls(
            name=str(data["name"]),
            provider=str(data.get("provider", "")),
            pillar=tuple(data.get("pillar", ("general",))),
            unit_key=str(data.get("unit_key", "firm")),
            frequency=str(data.get("frequency", "year")),
            licence=str(data.get("licence", "unspecified")),
            attribution=str(data.get("attribution", "")),
            redistribution=str(data.get("redistribution", "open")),
            tier=str(data.get("tier", "bulk")),
        )


def evaluate_deposit_verdict(
    sources: Iterable[DataMeta | Mapping[str, Any]],
    column_origins: Mapping[str, Iterable[str]] | None = None,
) -> dict[str, Any]:
    """
    Compute a bundle-level public deposit verdict (`PUBLIC_REDISTRIBUTION_OK` or
    `RESTRICTED_COLUMNS_PRESENT`) from the exact sources/adapters consumed and optional
    column-to-source lineage.
    """
    metas: dict[str, DataMeta] = {}
    for s in sources:
        m = s if isinstance(s, DataMeta) else DataMeta.from_dict(s)
        metas[m.name] = m

    ordered = [metas[k] for k in sorted(metas)]
    open_names = [m.name for m in ordered if m.redistribution == "open"]
    fetch_only_names = [m.name for m in ordered if m.redistribution == "fetch_only"]
    proprietary_names = [m.name for m in ordered if m.redistribution == "proprietary"]

    attributions: list[str] = []
    for m in ordered:
        text = (m.attribution or m.provider).strip()
        if text:
            line = f"{m.name}: {text} [{m.licence}]"
            if line not in attributions:
                attributions.append(line)

    restricted_set = set(fetch_only_names) | set(proprietary_names)
    restricted_columns: dict[str, dict[str, Any]] = {}
    for col, origins in sorted((column_origins or {}).items()):
        origin_list = sorted({str(o) for o in origins if str(o) in restricted_set})
        if origin_list:
            tiers = sorted({metas[o].redistribution for o in origin_list})
            restricted_columns[str(col)] = {
                "sources": origin_list,
                "redistribution": tiers,
                "licences": [metas[o].licence for o in origin_list],
            }

    can_publish = len(restricted_set) == 0
    verdict = "PUBLIC_REDISTRIBUTION_OK" if can_publish else "RESTRICTED_COLUMNS_PRESENT"

    return {
        "verdict": verdict,
        "can_publish_full_panel": can_publish,
        "open_sources": open_names,
        "fetch_only_sources": fetch_only_names,
        "proprietary_sources": proprietary_names,
        "attributions": attributions,
        "restricted_columns": restricted_columns,
        "sources": [m.to_dict() for m in ordered],
    }


def split_public_deposit(
    panel: pd.DataFrame,
    *,
    key_cols: Sequence[str],
    verdict: Mapping[str, Any],
    study_config: str = "study.yaml",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """
    Split `panel` into a Zenodo-safe public DataFrame (retaining `key_cols` and all
    non-restricted columns) plus a verification & rebuild manifest with per-column SHA-256
    digests for restricted (`fetch_only` / `proprietary`) columns.
    """
    restricted_map = dict(verdict.get("restricted_columns") or {})
    keys_set = {c for c in key_cols if c in panel.columns}
    redacted_cols = [c for c in panel.columns if c in restricted_map and c not in keys_set]
    kept_cols = [c for c in panel.columns if c not in set(redacted_cols)]

    public_df = panel[kept_cols].copy()

    fetch_only = list(verdict.get("fetch_only_sources") or [])
    proprietary = list(verdict.get("proprietary_sources") or [])
    rebuild_cmds: list[str] = []
    if fetch_only:
        rebuild_cmds.append(f"causaterra-ingest --sources {','.join(fetch_only)}")
    rebuild_cmds.append(f"causaterra-extract --config {study_config}")

    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "verdict": verdict.get("verdict", "PUBLIC_REDISTRIBUTION_OK"),
        "rows": int(len(panel)),
        "key_columns": [c for c in key_cols if c in panel.columns],
        "kept_columns": kept_cols,
        "redacted_columns": redacted_cols,
        "redacted_details": {c: restricted_map[c] for c in redacted_cols},
        "full_panel_sha256": _frame_sha256(panel),
        "public_panel_sha256": _frame_sha256(public_df),
        "column_sha256": {col: _series_sha256(panel[col]) for col in panel.columns},
        "fetch_only_sources": fetch_only,
        "proprietary_sources": proprietary,
        "attributions": list(verdict.get("attributions") or []),
        "rebuild_commands": rebuild_cmds,
    }
    return public_df, manifest


def verify_public_deposit(
    deposit_manifest_path: str | Path,
    *,
    public_panel_path: str | Path | None = None,
    reconstructed_panel_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Verify a public deposit bundle: checks `public_panel_sha256` against the public CSV/Parquet,
    and (when `reconstructed_panel_path` is given) verifies every column's SHA-256 against
    `column_sha256` to confirm bit-for-bit reconstruction of restricted columns.
    """
    mpath = Path(deposit_manifest_path)
    errors: list[str] = []
    if not mpath.exists():
        return {"ok": False, "errors": [f"Deposit manifest not found: {mpath}"], "checked_columns": 0}

    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    checked_cols = 0

    def _read(p: Path) -> pd.DataFrame:
        return pd.read_parquet(p) if p.suffix.lower() == ".parquet" else pd.read_csv(p, low_memory=False)

    if public_panel_path is not None:
        pp = Path(public_panel_path)
        if not pp.exists():
            errors.append(f"Public panel not found: {pp}")
        else:
            pub_df = _read(pp)
            redacted = set(manifest.get("redacted_columns") or [])
            leaked = sorted(redacted & set(pub_df.columns))
            if leaked:
                errors.append(f"Restricted columns leaked into public panel: {leaked}")
            for col in pub_df.columns:
                expected_col_hash = (manifest.get("column_sha256") or {}).get(col)
                if expected_col_hash and _series_sha256(pub_df[col]) != expected_col_hash:
                    errors.append(f"Public column SHA-256 mismatch: {col}")
                checked_cols += 1

    if reconstructed_panel_path is not None:
        rp = Path(reconstructed_panel_path)
        if not rp.exists():
            errors.append(f"Reconstructed panel not found: {rp}")
        else:
            rec_df = _read(rp)
            expected_cols = list((manifest.get("column_sha256") or {}).keys())
            missing = [c for c in expected_cols if c not in rec_df.columns]
            if missing:
                errors.append(f"Reconstructed panel missing expected columns: {missing}")
            for col, exp_hash in (manifest.get("column_sha256") or {}).items():
                if col in rec_df.columns:
                    if _series_sha256(rec_df[col]) != exp_hash:
                        errors.append(f"Reconstructed column SHA-256 mismatch: {col}")
                    checked_cols += 1

    return {"ok": len(errors) == 0, "errors": errors, "checked_columns": checked_cols}


__all__ = [
    "DataMeta",
    "VALID_REDISTRIBUTION",
    "VALID_SOURCE_TIERS",
    "evaluate_deposit_verdict",
    "split_public_deposit",
    "verify_public_deposit",
]
