"""
causaterra.core.study
High-level Study and StudyResult orchestrators for CausaTerra causal pipelines.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import tempfile
from typing import Any

import pandas as pd

from causaterra import econometrics
from causaterra.analyses import AnalysisContext, entry_columns, required_columns, run_analyses
from causaterra.core.manifest import RunManifest, sha256_bytes
from causaterra.core.metrics import compute_metrics, resolve_metrics
from causaterra.core.spec import StudySpec
from causaterra.reporting.bundle import ReportBundle


@dataclass
class StudyResult:
    """Container for all outputs produced by `Study(spec).run(...)`."""

    spec: StudySpec
    panel: pd.DataFrame
    stacked_panel: pd.DataFrame
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    figures: dict[str, bytes] = field(default_factory=dict)
    manifest: RunManifest = field(default_factory=RunManifest)
    _table_files: dict[str, bytes] = field(default_factory=dict, repr=False)

    def build_report_bundle(self, out_dir: str | Path) -> ReportBundle:
        """Construct a ReportBundle from an exported output directory."""
        return ReportBundle.from_dir(out_dir)

    def export(self, out_dir: str | Path | None = None, *, include_report: bool = True) -> Path:
        """
        Write all tables (`csv`, `md`, `tex`), figures, `run_manifest.json`,
        and optional `replication_report.md` to `out_dir`.
        """
        target = Path(out_dir) if out_dir is not None else Path(self.spec.out_dir)
        target.mkdir(parents=True, exist_ok=True)

        for filename, content in self._table_files.items():
            (target / filename).write_bytes(content)

        for filename, content in self.figures.items():
            (target / filename).write_bytes(content)

        self.manifest.record_artifacts(target)
        self.manifest.save(target / "run_manifest.json")

        if include_report:
            bundle = ReportBundle.from_dir(target)
            bundle.compile_markdown_report(target / "replication_report.md")
            # Refresh artifact hashes to include replication_report.md
            self.manifest.record_artifacts(target)
            self.manifest.save(target / "run_manifest.json")

        return target


class Study:
    """Declarative orchestrator: load, validate, compute metrics, stack, run analyses, record provenance."""

    def __init__(self, spec: StudySpec) -> None:
        self.spec = spec

    def _load_panel(
        self,
        panel: pd.DataFrame | None,
        panel_path: str | Path | None,
    ) -> tuple[pd.DataFrame, Path | None]:
        if panel is not None:
            return panel.copy(), None

        resolved = Path(panel_path) if panel_path is not None else (
            Path(self.spec.panel_path) if self.spec.panel_path else None
        )
        if resolved is None:
            raise ValueError("No panel DataFrame or panel_path provided to Study.run().")
        if not resolved.exists():
            raise FileNotFoundError(f"Panel file not found: {resolved}")

        if resolved.suffix.lower() == ".parquet":
            return pd.read_parquet(resolved), resolved
        return pd.read_csv(resolved, low_memory=False), resolved

    def _compute_requested_metrics(
        self, df: pd.DataFrame, entries: list[dict[str, Any]]
    ) -> tuple[pd.DataFrame, dict[str, str]]:
        """
        Resolve and compute the registered metrics behind the columns this study uses.

        Strict (`spec.metrics` and the outcomes of non-lenient entries): a metric whose
        inputs are missing raises MetricInputError unless the panel already carries its
        outputs. Lenient (every other column an entry names, plus `spec.controls`): the
        metric is skipped if its inputs are missing and the column is then unavailable.
        """
        outcomes, others = entry_columns(entries)
        strict = resolve_metrics(list(self.spec.metrics) + outcomes)
        strict_names = {m.name for m in strict}
        lenient = [m for m in resolve_metrics(others + list(self.spec.controls)) if m.name not in strict_names]
        return compute_metrics(df, strict + lenient, lenient=[m.name for m in lenient])

    def run(
        self,
        panel: pd.DataFrame | None = None,
        *,
        panel_path: str | Path | None = None,
    ) -> StudyResult:
        """Execute schema validation, metric computation, cohort stacking, analyses, and manifest capture."""
        df, source_path = self._load_panel(panel, panel_path)

        panel_bytes_sha256: str | None = None
        input_paths: list[Path] = []
        if source_path is not None:
            input_paths.append(source_path)
        else:
            # Hash the raw input DataFrame before any aliasing, overlays, or derived columns.
            panel_bytes_sha256 = sha256_bytes(df.to_csv(index=False).encode("utf-8"))

        # Normalize custom column aliases to canonical econometric columns (spec takes precedence)
        alias_map = {
            self.spec.unit_col: "ticker",
            self.spec.time_col: "year",
            self.spec.sector_col: "sector",
            self.spec.jurisdiction_col: "jurisdiction",
            self.spec.regime_col: "Regime",
        }
        for src_col, dst_col in alias_map.items():
            if src_col != dst_col and src_col in df.columns:
                df[dst_col] = df[src_col]

        if self.spec.adapters:
            from causaterra.plugins.overlay import load_adapter_overlays

            df = load_adapter_overlays(df, self.spec.adapters)

        entries = self.spec.analysis_entries()
        if not entries:
            raise ValueError("StudySpec names no analyses: set `analyses` and/or `preset`.")

        # Field-agnostic schema: core keys + columns the chosen analyses require.
        required = list(dict.fromkeys(list(econometrics.CORE_PANEL_COLUMNS) + required_columns(entries)))
        schema_meta = econometrics.validate_panel_schema(df, required)
        df, metric_status = self._compute_requested_metrics(df, entries)

        stacked = econometrics.build_stacked_panel(
            df,
            pre_window=self.spec.pre_window,
            post_window=self.spec.post_window,
            exclude_transitional_controls=self.spec.exclude_transitional_controls,
            binding_value=self.spec.binding_value,
            transitional_value=self.spec.transitional_value,
        )

        cohorts = (
            sorted(int(c) for c in stacked["cohort_c"].unique().tolist())
            if not stacked.empty and "cohort_c" in stacked.columns
            else []
        )
        attrition: dict[str, Any] = {
            "raw_rows": schema_meta["n_rows"],
            "raw_firms": schema_meta["n_firms"],
            "years": schema_meta["years"],
            "stacked_rows": int(len(stacked)),
            "stacked_firms": int(stacked["ticker"].nunique()) if not stacked.empty else 0,
            "stacked_cohorts": cohorts,
            "metrics": metric_status,
        }

        manifest = RunManifest.create(
            seed=self.spec.seed,
            bootstrap_reps=self.spec.reps,
            config_path=self.spec.config_path,
            input_paths=input_paths,
            panel_bytes_sha256=panel_bytes_sha256,
            attrition=attrition,
            spec_dict=self.spec.to_dict(),
        )

        tables: dict[str, pd.DataFrame] = {}
        table_files: dict[str, bytes] = {}
        figures: dict[str, bytes] = {}

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_out = Path(tmpdir)
            ctx = AnalysisContext.from_spec(self.spec, df, stacked, tmp_out)
            written = run_analyses(ctx, entries)
            econometrics.export_formatted_tables(
                tmp_out, self.spec.export_formats, csv_paths=[w["path"] for w in written]
            )
            manifest.tables = [{"name": w["table"], "analysis": w["analysis"]} for w in written]

            # Tables in run order; then their md/tex siblings and any figures.
            for w in written:
                try:
                    tables[w["table"]] = pd.read_csv(w["path"])
                except Exception:
                    tables[w["table"]] = pd.DataFrame()
                for ext in (".csv", ".md", ".tex"):
                    f = tmp_out / f"{w['table']}{ext}"
                    if f.exists():
                        table_files[f.name] = f.read_bytes()
            for p in sorted(tmp_out.iterdir()):
                if p.is_file() and p.suffix.lower() in {".pdf", ".png"}:
                    figures[p.name] = p.read_bytes()

        return StudyResult(
            spec=self.spec,
            panel=df,
            stacked_panel=stacked,
            tables=tables,
            figures=figures,
            manifest=manifest,
            _table_files=table_files,
        )
