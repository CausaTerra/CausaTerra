"""
causaterra.cli
Command-line entry points.

    causaterra-run --config study.yaml [--panel panel.csv] [--out-dir outputs] [--reps 999]
    causaterra-verify --manifest outputs/run_manifest.json [--root DIR] [--home DIR] [--panel FILE] [--rerun]
    causaterra-ingest [--home DIR] [--sources a,b] [--refresh] [--offline] [--list]
    causaterra-extract --config study.yaml [--home DIR]
"""

from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path

from causaterra.core.manifest import RunManifest
from causaterra.core.rerun import rerun
from causaterra.core.spec import StudySpec
from causaterra.core.study import Study


def _command(args: argparse.Namespace) -> list[str]:
    """The command as given, rebuilt from the parsed options. Paths are made portable on save."""
    command = ["causaterra-run"]
    for flag, value in (
        ("--config", args.config),
        ("--panel", args.panel),
        ("--out-dir", args.out_dir),
        ("--reps", args.reps),
        ("--format", args.format),
    ):
        if value is not None:
            command += [flag, str(value.resolve() if isinstance(value, Path) else value)]
    if args.no_report:
        command.append("--no-report")
    return command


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
    result.manifest.command = _command(args)
    att = result.manifest.attrition
    print(f"[CausaTerra] Panel: {att['raw_rows']} rows, {att['raw_firms']} units; "
          f"stacked: {att.get('stacked_rows', 0)} rows, cohorts {att.get('stacked_cohorts', [])}")
    target = result.export(out_dir, include_report=not args.no_report)
    print(f"[CausaTerra] {len(result.tables)} tables ({','.join(spec.export_formats)}) and manifest written to {target}")
    return 0


def _printable(text: str) -> str:
    """`text` on one line, with control characters shown instead of sent to the terminal."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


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
    parser.add_argument("--root", type=Path, default=None, help="Study folder that recorded paths are read from.")
    parser.add_argument("--home", type=Path, default=None, help="Data home that $CAUSATERRA_HOME paths are read from.")
    parser.add_argument("--panel", type=Path, default=None, help="The panel file, accepted only if its hash matches.")
    parser.add_argument("--rerun", action="store_true", help="Recompute the tables from the recorded spec and panel.")
    args = parser.parse_args(argv)

    report = RunManifest.verify(
        args.manifest, check_inputs=not args.skip_inputs, root=args.root, home=args.home, panel=args.panel
    )
    print(f"[Verify] Checked {report['checked_files']} file(s) from {report['manifest_path']}")
    again = None
    if args.rerun:
        if report["refused"]:
            report["errors"].append("Not re-run: the manifest was refused above.")
        else:
            # The study's own messages can carry the sender's column names, so they are
            # held back and shown marked, one safe line each.
            said = io.StringIO()
            try:
                with redirect_stdout(said), redirect_stderr(said):
                    again = rerun(args.manifest, root=args.root, home=args.home, panel=args.panel)
            finally:
                for line in said.getvalue().splitlines():
                    print(f"  [RUN] {_printable(line)}")
            print(f"[Verify] Re-run compared {again['tables_compared']} table(s).")
            report["errors"] += [e for e in again["errors"] if e not in report["errors"]]
            report["warnings"] += again["warnings"]
        report["ok"] = not report["errors"]
    for warn in report["warnings"]:
        print(f"  [WARN] {_printable(warn)}")
    for err in report["errors"]:
        print(f"  [ERROR] {_printable(err)}")

    if report["ok"]:
        if again:
            print("[Verify] The re-run compared the CSV tables only; other files were checked against "
                  "the hashes in the manifest.")
        print("[Verify] PASSED: all hashes and expected outputs verified.")
        return 0

    print("[Verify] FAILED.")
    return 1


def ingest_cli(argv: list[str] | None = None) -> int:
    """CLI entry point for `causaterra-ingest`: fetch and build sources in the data home."""
    from causaterra.warehouse import DataHome, ingest, list_sources

    parser = argparse.ArgumentParser(description="Fetch free and open sources into the CausaTerra data home.")
    parser.add_argument("--home", type=Path, default=None, help="Data home (default: $CAUSATERRA_HOME, else the repository data/ folder).")
    parser.add_argument("--sources", type=str, default=None, help="Comma-separated source names (default: all).")
    parser.add_argument("--universe", type=Path, default=None, help="Target entity universe CSV/Parquet (required for Tier B scoped sources).")
    parser.add_argument("--refresh", action="store_true", help="Download again even when raw files exist.")
    parser.add_argument("--offline", action="store_true", help="Rebuild processed tables from raw files only.")
    parser.add_argument("--list", action="store_true", help="List the registered sources and exit.")
    args = parser.parse_args(argv)
    if args.list:
        for name in list_sources():
            print(name)
        return 0
    home = DataHome(args.home)
    names = [n.strip() for n in args.sources.split(",") if n.strip()] if args.sources else None
    try:
        status = ingest(home, names, refresh=args.refresh, fetch=not args.offline, universe=args.universe)
    except KeyError as exc:
        parser.error(str(exc.args[0]) if exc.args else str(exc))
    for name, st in status.items():
        print(f"[Ingest] {name}: {st}")
    print(f"[Ingest] Data home: {home.root}")
    return 0 if all(st == "ok" for st in status.values()) else 1


def extract_cli(argv: list[str] | None = None) -> int:
    """CLI entry point for `causaterra-extract`: build a study's panel from the data home into its folder."""
    from causaterra.warehouse import DataHome, extract_panel

    parser = argparse.ArgumentParser(description="Extract a study's panel from the CausaTerra data home.")
    parser.add_argument("--config", type=Path, required=True, help="Study YAML config with an `extract:` section.")
    parser.add_argument("--home", type=Path, default=None, help="Data home (default: $CAUSATERRA_HOME, else the repository data/ folder).")
    parser.add_argument("--public-deposit", action="store_true", help="Also emit a Zenodo-safe public panel with restricted columns redacted + SHA-256 verification manifest.")
    args = parser.parse_args(argv)
    spec = StudySpec.from_yaml(args.config)
    if not spec.extract:
        parser.error(f"{args.config} has no `extract:` section")
    out = extract_panel(
        spec.extract,
        study_dir=args.config.resolve().parent,
        home=DataHome(args.home),
        public_deposit=True if args.public_deposit else None,
        study_config_name=args.config.name,
    )
    print(f"[Extract] Panel written to {out}")
    return 0
