"""
causaterra.core.spec
Declarative, validated StudySpec configuration model for CausaTerra studies.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

VALID_EXPORT_FORMATS = frozenset({"csv", "md", "tex"})


@dataclass
class StudySpec:
    """
    Validated specification for a CausaTerra study.

    The panel keys say which columns hold the unit, time, sector, cluster and treatment.
    The tables come from `analyses` (explicit entries) and/or `preset` (a named table set
    with `preset_options`); the preset's entries run first.
    """

    # Paths
    panel_path: str | None = None
    out_dir: str = "outputs"
    config_path: str | None = None

    # Panel keys
    unit_col: str = "ticker"
    time_col: str = "year"
    sector_col: str = "sector"
    jurisdiction_col: str = "jurisdiction"
    cluster_secondary_col: str = "ticker"
    bootstrap_cluster_col: str = "jurisdiction"
    regime_col: str = "Regime"

    # Staggered cohort rules
    binding_value: int = 2
    transitional_value: int = 1
    pre_window: int = 3
    post_window: int = 2
    exclude_transitional_controls: bool = False

    # Controls added to every regression that takes them (analyses may override)
    controls: list[str] = field(default_factory=list)
    adapters: list[str] = field(default_factory=list)
    # Registered metrics (names or produced columns) to compute even if no analysis names
    # them. Metrics behind the columns analyses use are resolved automatically.
    metrics: list[str] = field(default_factory=list)

    # Tables: a named preset and/or explicit analysis entries
    preset: str | None = None
    preset_options: dict[str, Any] = field(default_factory=dict)
    analyses: list[dict[str, Any]] = field(default_factory=list)
    # How `causaterra-extract` builds this study's panel from the data home (see causaterra.warehouse.extract).
    extract: dict[str, Any] = field(default_factory=dict)

    # Bootstrap & export
    reps: int = 999
    seed: int = 42
    export_formats: list[str] = field(default_factory=lambda: ["csv", "md", "tex"])

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate panel keys, cohort windows, bootstrap settings, export formats and analyses."""
        required_cols = [
            ("unit_col", self.unit_col),
            ("time_col", self.time_col),
            ("sector_col", self.sector_col),
            ("jurisdiction_col", self.jurisdiction_col),
            ("regime_col", self.regime_col),
        ]
        for field_name, val in required_cols:
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"StudySpec.{field_name} must be a non-empty string.")

        if self.pre_window < 1:
            raise ValueError(f"StudySpec.pre_window must be >= 1, got {self.pre_window}.")
        if self.post_window < 0:
            raise ValueError(f"StudySpec.post_window must be >= 0, got {self.post_window}.")
        if self.binding_value == self.transitional_value:
            raise ValueError("StudySpec.binding_value and transitional_value must be distinct.")
        if self.reps < 0:
            raise ValueError(f"StudySpec.reps must be >= 0, got {self.reps}.")

        if not self.export_formats:
            raise ValueError("StudySpec.export_formats must contain at least one format.")
        normalized_fmts = [f.strip().lower() for f in self.export_formats]
        invalid = set(normalized_fmts) - VALID_EXPORT_FORMATS
        if invalid:
            raise ValueError(
                f"Unsupported export_formats {sorted(invalid)}; allowed: {sorted(VALID_EXPORT_FORMATS)}."
            )
        self.export_formats = normalized_fmts

        for name in ("controls", "adapters", "metrics"):
            val = getattr(self, name)
            if isinstance(val, str):
                setattr(self, name, [val])

        from causaterra.analyses import check_entry
        from causaterra.analyses.presets import get_preset

        self.preset_options = dict(self.preset_options or {})
        if self.preset:
            get_preset(self.preset).resolve_options(self.preset_options)
        elif self.preset_options:
            raise ValueError("StudySpec.preset_options is set but no preset is named.")
        self.analyses = [dict(a) for a in (self.analyses or [])]
        for entry in self.analyses:
            check_entry(entry)

    def analysis_entries(self) -> list[dict[str, Any]]:
        """The preset's entries (if any) followed by the explicit `analyses`."""
        from causaterra.analyses.presets import expand_preset

        entries = expand_preset(self.preset, self.preset_options) if self.preset else []
        return entries + [dict(a) for a in self.analyses]

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, config_path: str | Path | None = None) -> StudySpec:
        """
        Build a validated StudySpec from a flat dictionary of StudySpec fields, or from the
        nested layout that groups panel keys under `identifiers` and cohort rules under
        `stacked_did`. Flat keys take precedence.
        """
        if not isinstance(data, dict):
            raise ValueError("StudySpec.from_dict expects a dictionary.")

        known = {f for f in cls.__dataclass_fields__} | {"panel", "identifiers", "stacked_did"}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(
                f"Unknown StudySpec keys {unknown}. Outcomes and other table settings belong in "
                "`analyses` or `preset_options`."
            )

        ident = data.get("identifiers", {}) or {}
        sd = data.get("stacked_did", {}) or {}

        def _list(key: str) -> list:
            return [v for v in (data.get(key) or []) if not (isinstance(v, str) and not v.strip())]

        kwargs: dict[str, Any] = {
            "panel_path": data.get("panel_path", data.get("panel")),
            "out_dir": str(data.get("out_dir", "outputs")),
            "config_path": str(config_path) if config_path is not None else data.get("config_path"),
            "unit_col": data.get("unit_col", ident.get("unit", "ticker")),
            "time_col": data.get("time_col", ident.get("time", "year")),
            "sector_col": data.get("sector_col", ident.get("sector", "sector")),
            "jurisdiction_col": data.get("jurisdiction_col", ident.get("cluster_primary", "jurisdiction")),
            "cluster_secondary_col": data.get("cluster_secondary_col", ident.get("cluster_secondary", "ticker")),
            "bootstrap_cluster_col": data.get("bootstrap_cluster_col", ident.get("bootstrap_cluster", "jurisdiction")),
            "regime_col": data.get("regime_col", sd.get("treatment_col", "Regime")),
            "binding_value": int(data.get("binding_value", sd.get("binding_value", 2))),
            "transitional_value": int(data.get("transitional_value", sd.get("transitional_value", 1))),
            "pre_window": int(data.get("pre_window", sd.get("pre_window", 3))),
            "post_window": int(data.get("post_window", sd.get("post_window", 2))),
            "exclude_transitional_controls": bool(
                data.get("exclude_transitional_controls", sd.get("exclude_transitional_controls", False))
            ),
            "controls": [str(c).strip() for c in _list("controls")],
            "adapters": [str(a).strip() for a in _list("adapters")],
            "metrics": [str(m).strip() for m in _list("metrics")],
            "preset": data.get("preset"),
            "preset_options": dict(data.get("preset_options") or {}),
            "analyses": list(data.get("analyses") or []),
            "extract": dict(data.get("extract") or {}),
            "reps": int(data.get("reps", sd.get("bootstrap_reps", 999))),
            "seed": int(data.get("seed", sd.get("seed", 42))),
            "export_formats": list(data.get("export_formats", ["csv", "md", "tex"])),
        }
        return cls(**kwargs)

    @classmethod
    def from_yaml(cls, path: str | Path) -> StudySpec:
        """Load and validate a StudySpec from a YAML configuration file."""
        cfg_path = Path(path)
        if not cfg_path.exists():
            raise FileNotFoundError(f"StudySpec YAML file not found: {cfg_path}")
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        return cls.from_dict(raw, config_path=cfg_path)

    def resolve_paths(
        self,
        root: Path,
        *,
        panel_override: Path | None = None,
        out_dir_override: Path | None = None,
    ) -> tuple[Path | None, Path]:
        """Resolve `panel_path` and `out_dir` relative to `root`, honouring explicit overrides."""
        if panel_override is not None:
            panel_p: Path | None = panel_override
        elif self.panel_path:
            raw_panel = Path(self.panel_path)
            panel_p = raw_panel if raw_panel.is_absolute() else (root / raw_panel)
        else:
            panel_p = None

        if out_dir_override is not None:
            out_p = out_dir_override
        else:
            raw_out = Path(self.out_dir or "outputs")
            out_p = raw_out if raw_out.is_absolute() else (root / raw_out)

        return panel_p, out_p

    def to_dict(self) -> dict[str, Any]:
        """Serialize StudySpec to a plain dictionary."""
        return asdict(self)
