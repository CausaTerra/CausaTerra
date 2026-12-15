"""
causaterra.reporting.bundle
ReportBundle: collects a run's tables, figures and manifest and compiles a
self-contained replication_report.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from causaterra.core.manifest import RunManifest


@dataclass
class ReportBundle:
    """Collects exported tables (csv/md/tex), figures, and manifest into a single bundle."""

    out_dir: Path
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    table_files: dict[str, list[Path]] = field(default_factory=dict)
    figures: list[Path] = field(default_factory=list)
    manifest: RunManifest | None = None

    @classmethod
    def from_dir(cls, out_dir: str | Path) -> ReportBundle:
        """
        Scan an output directory. Tables are those the manifest records (in run order);
        without a manifest, every CSV in the directory. Figures are its PDF/PNG files.
        """
        root = Path(out_dir)
        tables: dict[str, pd.DataFrame] = {}
        table_files: dict[str, list[Path]] = {}
        figures: list[Path] = []
        manifest = None
        if root.exists():
            manifest_path = root / "run_manifest.json"
            manifest = RunManifest.load(manifest_path) if manifest_path.exists() else None
            stems = (
                [t["name"] for t in manifest.tables]
                if manifest is not None and manifest.tables
                else [p.stem for p in sorted(root.glob("*.csv"))]
            )
            for stem in stems:
                for ext in (".csv", ".md", ".tex"):
                    p = root / f"{stem}{ext}"
                    if p.exists():
                        table_files.setdefault(stem, []).append(p)
                csv = root / f"{stem}.csv"
                if csv.exists():
                    try:
                        tables[stem] = pd.read_csv(csv)
                    except Exception:
                        tables[stem] = pd.DataFrame()
            figures = [p for p in sorted(root.iterdir()) if p.suffix.lower() in {".pdf", ".png"}]

        return cls(
            out_dir=root,
            tables=tables,
            table_files=table_files,
            figures=figures,
            manifest=manifest,
        )

    def _table_md(self, name: str, max_rows: int = 25) -> str:
        df = self.tables.get(name)
        if df is None or df.empty:
            return "_Not generated or empty._\n"
        if len(df) > max_rows:
            return df.head(max_rows).to_markdown(index=False) + f"\n\n_Showing first {max_rows} of {len(df)} rows._\n"
        return df.to_markdown(index=False) + "\n"

    def compile_markdown_report(self, output_path: str | Path | None = None) -> Path:
        """
        Generate a single self-contained `replication_report.md` summarizing
        run metadata, sample attrition and every table, in run order.
        """
        target = Path(output_path) if output_path is not None else (self.out_dir / "replication_report.md")
        target.parent.mkdir(parents=True, exist_ok=True)

        lines: list[str] = [
            "# `CausaTerra` Replication Report",
            "",
        ]

        # 1. Reproducibility Metadata
        lines.append("## 1. Run Metadata & Reproducibility")
        if self.manifest is not None:
            m = self.manifest
            lines.extend(
                [
                    f"- **Package Version:** `{m.package_version}`",
                    f"- **Timestamp (UTC):** `{m.created_at_utc}`",
                    f"- **Python / Platform:** `{m.python_version}` (`{m.platform}`)",
                    f"- **Bootstrap Reps / Seed:** `{m.bootstrap_reps}` / `{m.seed}`",
                ]
            )
            if m.config_sha256:
                lines.append(f"- **Config SHA-256:** `{m.config_sha256}` (`{m.config_path}`)")
            for inp in m.input_files:
                lines.append(f"- **Input SHA-256:** `{inp.get('sha256')}` (`{inp.get('path')}`)")
        else:
            lines.append("_No `run_manifest.json` attached._")
        lines.append("")

        # 2. Sample attrition
        lines.append("## 2. Sample Attrition")
        if self.manifest is not None and self.manifest.attrition:
            att_rows = [{"stage": k, "value": v} for k, v in self.manifest.attrition.items()]
            lines.append(pd.DataFrame(att_rows).to_markdown(index=False))
        else:
            lines.append("_No attrition recorded._")
        lines.append("")

        # 3. Tables, in run order
        lines.append("## 3. Tables")
        analysis_of = {t["name"]: t.get("analysis", "") for t in (self.manifest.tables if self.manifest else [])}
        if not self.tables:
            lines.append("_No tables generated._\n")
        for name in self.tables:
            label = f" ({analysis_of[name]})" if analysis_of.get(name) else ""
            lines.append(f"### `{name}`{label}")
            lines.append(self._table_md(name))

        # 4. Artifact inventory
        lines.append("## 4. Artifact Inventory")
        if self.table_files:
            for stem, paths in sorted(self.table_files.items()):
                exts = ", ".join(p.suffix.lstrip(".") for p in paths)
                lines.append(f"- `{stem}` ({exts})")
        for fig in self.figures:
            lines.append(f"- `{fig.name}`")
        lines.append("")

        # 5. Data licences & public deposit verdict
        if self.manifest is not None and (self.manifest.deposit_verdict or self.manifest.data_sources):
            verdict = self.manifest.deposit_verdict or {}
            lines.append("## 5. Data Licences & Zenodo Deposit Checklist")
            if verdict:
                lines.append(f"- **Verdict:** `{verdict.get('verdict', 'UNSPECIFIED')}`")
                lines.append(
                    f"- **Full Panel Publicly Redistributable:** `{'Yes' if verdict.get('can_publish_full_panel') else 'No — use --public-deposit'}`"
                )
                for attr in verdict.get("attributions") or []:
                    lines.append(f"- **Attribution:** {attr}")
                restricted = verdict.get("restricted_columns") or {}
                if restricted:
                    cols_str = ", ".join(f"`{c}`" for c in sorted(restricted))
                    lines.append(f"- **Restricted Columns (redact for Zenodo):** {cols_str}")
            lines.append("")

        target.write_text("\n".join(lines), encoding="utf-8")
        return target
