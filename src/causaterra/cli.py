"""
causaterra.cli
Command-line entry points.

    causaterra-run --config study.yaml [--panel panel.csv] [--out-dir outputs] [--reps 999]
    causaterra-verify --manifest outputs/run_manifest.json
"""

from __future__ import annotations

import argparse
from pathlib import Path

from causaterra.core.manifest import RunManifest
from causaterra.core.spec import StudySpec
from causaterra.core.study import Study


def run_study_cli(argv: list[str] | None = None) -> int:
    """CLI entry point for `causaterra-run`: run a study from its YAML config and export it."""
    parser = argparse.ArgumentParser(description="Run a CausaTerra study from a YAML config.")
    parser.add_argument("--config", type=Path, required=True, help="Study YAML config.")
    parser.add_argument("--panel", type=Path, default=None, help="Panel CSV/Parquet (overrides the config).")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (overrides the config).")
    parser.add_argument("--reps", type=int, default=None, help="Wild cluster bootstrap replications.")
    parser.add_argument("--format", type=str, default=None, help="Comma-separated export formats: csv,md,tex.")
    parser.add_argument("--no-report", action="store_true", help="Skip replication_report.md.")
    args = parser.parse_args(argv)

    spec = StudySpec.from_yaml(args.config)
    if args.reps is not None:
        spec.reps = args.reps
    if args.format:
        spec.export_formats = [f.strip().lower() for f in args.format.split(",") if f.strip()]
    spec.validate()

    # Relative paths in the config are resolved against the config's own folder.
    panel_path, out_dir = spec.resolve_paths(
        args.config.resolve().parent, panel_override=args.panel, out_dir_override=args.out_dir
    )
    if panel_path is None:
        parser.error("No panel given: set `panel` in the config or pass --panel.")
    if not panel_path.exists():
        parser.error(f"Panel file not found: {panel_path}")

    result = Study(spec).run(panel_path=panel_path)
    att = result.manifest.attrition
    print(f"[CausaTerra] Panel: {att['raw_rows']} rows, {att['raw_firms']} units; "
          f"stacked: {att['stacked_rows']} rows, cohorts {att['stacked_cohorts']}")
    target = result.export(out_dir, include_report=not args.no_report)
    print(f"[CausaTerra] {len(result.tables)} tables ({','.join(spec.export_formats)}) and manifest written to {target}")
    return 0


def verify_manifest_cli(argv: list[str] | None = None) -> int:
    """CLI entry point for `causaterra-verify`: validate a run_manifest.json and its outputs."""
    parser = argparse.ArgumentParser(description="Verify a CausaTerra run_manifest.json and output artifacts.")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("outputs") / "run_manifest.json",
        help="Path to run_manifest.json.",
    )
    parser.add_argument(
        "--skip-inputs",
        action="store_true",
        help="Skip verifying input dataset and config SHA-256 hashes.",
    )
    args = parser.parse_args(argv)

    report = RunManifest.verify(args.manifest, check_inputs=not args.skip_inputs)
    print(f"[Verify] Checked {report['checked_files']} file(s) from {report['manifest_path']}")
    for warn in report["warnings"]:
        print(f"  [WARN] {warn}")
    for err in report["errors"]:
        print(f"  [ERROR] {err}")

    if report["ok"]:
        print("[Verify] PASSED: all hashes and expected outputs verified.")
        return 0

    print("[Verify] FAILED.")
    return 1
