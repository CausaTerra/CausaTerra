"""
causaterra.core.study
High-level Study and StudyResult orchestrators for CausaTerra pipelines across all four
fields (causal panel designs as well as non-causal cross-sectional/longitudinal assessments).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import tempfile
from typing import Any

import pandas as pd

from causaterra import econometrics
from causaterra.analyses import AnalysisContext, entry_columns, get_analysis, required_columns, run_analyses
from causaterra.core.licence import DataMeta, evaluate_deposit_verdict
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
    """Declarative orchestrator: load, validate, compute metrics, apply design, run analyses, record provenance."""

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
        """
        outcomes, others = entry_columns(entries)
        strict = resolve_metrics(list(self.spec.metrics) + outcomes)
        strict_names = {m.name for m in strict}
        lenient = [m for m in resolve_metrics(others + list(self.spec.controls)) if m.name not in strict_names]
        return compute_metrics(df, strict + lenient, lenient=[m.name for m in lenient])

    def _required_base_columns(self, entries: list[dict[str, Any]]) -> list[str]:
        """
        Derive the minimum required base columns from `spec` and `entries`:
        - `unit_col` always; `time_col` when configured (None allowed for cross-sectional runs).
        - Design treatment/dose column when `design.type != 'none'`.
        - Primary cluster / sector / group-by columns only when required by stacking or an analysis.
        """
        design = self.spec.resolved_design()
        req: list[str] = [self.spec.unit_col]
        if self.spec.time_col is not None:
            req.append(self.spec.time_col)

        any_stacked = any(
            bool(e.get("requires_stacked", get_analysis(str(e["name"])).needs_stacked)) for e in entries
        )
        if design.type in ("absorbing_binary", "on_off") and design.treatment_col:
            req.append(design.treatment_col)
        elif design.type == "continuous_dose" and design.dose_col:
            req.append(design.dose_col)

        if any_stacked:
            if self.spec.time_col is None:
                raise ValueError("Stacked causal analyses require a longitudinal `time_col`.")
            if self.spec.jurisdiction_col:
                req.append(self.spec.jurisdiction_col)

        for entry in entries:
            if entry.get("name") == "coverage":
                by_col = entry.get("by", "jurisdiction")
                if by_col == "jurisdiction" and self.spec.jurisdiction_col:
                    req.append(self.spec.jurisdiction_col)
                elif isinstance(by_col, str):
                    req.append(by_col)

        req.extend(required_columns(entries))
        return list(dict.fromkeys(req))

    @staticmethod
    def _load_extract_provenance(source_path: Path | None) -> tuple[list[DataMeta], dict[str, list[str]]]:
        """Load source licence metadata and column origins from `<panel>.provenance.json` when present."""
        if source_path is None:
            return [], {}
        prov_path = source_path.with_suffix(source_path.suffix + ".provenance.json")
        if not prov_path.exists():
            return [], {}
        try:
            prov = json.loads(prov_path.read_text(encoding="utf-8"))
            metas = [DataMeta.from_dict(d) for d in (prov.get("data_sources") or [])]
            origins = {str(k): [str(x) for x in v] for k, v in (prov.get("column_origins") or {}).items()}
            return metas, origins
        except Exception:
            return [], {}

    def run(
        self,
        panel: pd.DataFrame | None = None,
        *,
        panel_path: str | Path | None = None,
    ) -> StudyResult:
        """Execute schema validation, metric computation, design preparation, analyses, and manifest capture."""
        df, source_path = self._load_panel(panel, panel_path)

        panel_bytes_sha256: str | None = None
        input_paths: list[Path] = []
        if source_path is not None:
            input_paths.append(source_path)
        else:
            panel_bytes_sha256 = sha256_bytes(df.to_csv(index=False).encode("utf-8"))

        prov_metas, col_origins = self._load_extract_provenance(source_path)
        design = self.spec.resolved_design()

        # Mirror configured panel keys to canonical convenience aliases only when present,
        # preserving compatibility for custom user analyses without forcing unused dimensions.
        alias_pairs = [
            (self.spec.unit_col, "ticker"),
            (self.spec.time_col, "year"),
            (self.spec.sector_col, "sector"),
            (self.spec.jurisdiction_col, "jurisdiction"),
            (design.treatment_col if design.type in ("absorbing_binary", "on_off") else self.spec.regime_col, "Regime"),
        ]
        for src_col, dst_col in alias_pairs:
            if src_col is not None and src_col != dst_col and src_col in df.columns:
                df[dst_col] = df[src_col]

        if self.spec.adapters:
            from causaterra.plugins.overlay import load_adapter_overlays_with_meta

            df, adapter_metas, adapter_origins = load_adapter_overlays_with_meta(
                df,
                self.spec.adapters,
                unit_col=self.spec.unit_col,
                time_col=self.spec.time_col,
            )
            # Re-sync canonical aliases if an adapter updated a primary key column
            for src_col, dst_col in alias_pairs:
                if src_col is not None and src_col != dst_col and src_col in df.columns:
                    df[dst_col] = df[src_col]
            prov_metas.extend(adapter_metas)
            for col, srcs in adapter_origins.items():
                bucket = col_origins.setdefault(col, [])
                for s in srcs:
                    if s not in bucket:
                        bucket.append(s)

        entries = self.spec.analysis_entries()
        if not entries:
            raise ValueError("StudySpec names no analyses: set `analyses` and/or `preset`.")

        required = self._required_base_columns(entries)
        schema_meta = econometrics.validate_panel_schema(
            df,
            required,
            unit_col=self.spec.unit_col,
            time_col=self.spec.time_col,
        )
        df, metric_status = self._compute_requested_metrics(df, entries)

        if design.type == "absorbing_binary" and self.spec.time_col is not None and design.treatment_col in df.columns:
            stacked = econometrics.build_stacked_panel(
                df,
                pre_window=design.pre_window,
                post_window=design.post_window,
                exclude_transitional_controls=design.exclude_transitional_controls,
                binding_value=design.treated_value,
                transitional_value=design.transitional_value,
                unit_col=self.spec.unit_col,
                time_col=self.spec.time_col,
                treatment_col=design.treatment_col,
                sector_col=self.spec.sector_col,
            )
        else:
            stacked = pd.DataFrame()

        cohorts = (
            sorted(int(c) for c in stacked["cohort_c"].unique().tolist())
            if not stacked.empty and "cohort_c" in stacked.columns
            else []
        )
        ucol_in_stacked = self.spec.unit_col if self.spec.unit_col in stacked.columns else "ticker"
        attrition: dict[str, Any] = {
            "design_type": design.type,
            "raw_rows": schema_meta["n_rows"],
            "raw_firms": schema_meta["n_firms"],
            "years": schema_meta["years"],
            "stacked_rows": int(len(stacked)),
            "stacked_firms": int(stacked[ucol_in_stacked].nunique()) if not stacked.empty else 0,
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
        if prov_metas:
            verdict = evaluate_deposit_verdict(prov_metas, col_origins)
            manifest.data_sources = verdict["sources"]
            manifest.deposit_verdict = verdict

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
