"""
Generate the golden reference tables for the carbon-accounting preset.

The committed tables are the reference results; every later change must reproduce them.
Never regenerate them to make a failing test pass. Regenerating requires a deliberate,
documented decision that the reference results themselves should change.

Cases:
  reference       quickstart panel (pre_window = 3)
  reference_rich  panel_reference_rich.csv (pre_window = 4); identifies ln_Assets, Big4 moderation,
             leave-one-out triple interaction, firm-varying Shock_t1 and the -3y placebo

    .venv\\Scripts\\python tests\\golden\\generate_golden.py reference_rich
"""

from __future__ import annotations

import sys
from pathlib import Path

GOLDEN_DIR = Path(__file__).resolve().parent
CASES: dict[str, tuple[Path, Path]] = {
    "reference": (GOLDEN_DIR / "panel_reference.csv", GOLDEN_DIR / "config_reference.yaml"),
    "reference_rich": (GOLDEN_DIR / "panel_reference_rich.csv", GOLDEN_DIR / "config_reference_rich.yaml"),
}


def out_dir(case: str) -> Path:
    return GOLDEN_DIR / case


def run_reference(case: str = "reference"):
    """Run the study for `case` exactly as the golden test does; return StudyResult."""
    import causaterra as pkg

    panel, config = CASES[case]
    spec = pkg.StudySpec.from_yaml(config)
    spec.export_formats = ["csv"]
    spec.adapters = []
    spec.validate()
    return pkg.Study(spec).run(panel_path=panel)


def main(cases: list[str]) -> None:
    for case in cases:
        result = run_reference(case)
        target = out_dir(case)
        target.mkdir(parents=True, exist_ok=True)
        for name, df in sorted(result.tables.items()):
            df.to_csv(target / f"{name}.csv", index=False)
        print(f"[{case}] wrote {len(result.tables)} golden tables to {target}")


if __name__ == "__main__":
    main(sys.argv[1:] or list(CASES))
