"""
causaterra.core.spec
Declarative, validated StudySpec v2 configuration model for CausaTerra studies across all
four fields (`carbon_accounting`, `climate`, `greenops`, `lcsa`).

Supports both:
- `StudySpec` v2 structured blocks (`study:`, `panel:`, `design:`, `packs:`, `outputs:`),
  including non-causal cross-sectional/panel studies (`design: {type: none}`), reversible
  treatments (`design: {type: on_off}`), and continuous exposures (`design: {type: continuous_dose}`);
- Legacy flat keys (`unit_col`, `time_col`, `sector_col`, `jurisdiction_col`, `regime_col`,
  `binding_value`, `pre_window`, ...) and `identifiers:` / `stacked_did:` layouts.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

VALID_EXPORT_FORMATS = frozenset({"csv", "md", "tex"})
VALID_DESIGN_TYPES = frozenset({"none", "absorbing_binary", "on_off", "continuous_dose"})


@dataclass
class DesignSpec:
    """Pluggable causal or non-causal study design configuration."""

    type: str = "absorbing_binary"
    treatment_col: str | None = "Regime"
    dose_col: str | None = None
    treated_value: int | float = 2
    transitional_value: int | float | None = 1
    pre_window: int = 3
    post_window: int = 2
    exclude_transitional_controls: bool = False

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        dtype = str(self.type).strip().lower()
        if dtype not in VALID_DESIGN_TYPES:
            raise ValueError(
                f"DesignSpec.type must be one of {sorted(VALID_DESIGN_TYPES)}, got {self.type!r}."
            )
        self.type = dtype
        if dtype in ("absorbing_binary", "on_off"):
            if not isinstance(self.treatment_col, str) or not self.treatment_col.strip():
                raise ValueError(f"DesignSpec(type={dtype!r}) requires a non-empty `treatment_col`.")
            if self.transitional_value is not None and self.treated_value == self.transitional_value:
                raise ValueError("DesignSpec.treated_value and transitional_value must be distinct.")
        if dtype == "absorbing_binary":
            if self.pre_window < 1:
                raise ValueError(f"StudySpec.pre_window must be >= 1, got {self.pre_window}.")
            if self.post_window < 0:
                raise ValueError(f"StudySpec.post_window must be >= 0, got {self.post_window}.")
        if dtype == "continuous_dose":
            if not isinstance(self.dose_col, str) or not self.dose_col.strip():
                raise ValueError("DesignSpec(type='continuous_dose') requires a non-empty `dose_col`.")

    @classmethod
    def from_dict(cls, data: DesignSpec | dict[str, Any]) -> DesignSpec:
        if isinstance(data, DesignSpec):
            return data
        if not isinstance(data, dict):
            raise ValueError(f"DesignSpec expects a mapping, got {type(data).__name__}.")
        known = {
            "type",
            "treatment_col",
            "dose_col",
            "treated_value",
            "binding_value",
            "transitional_value",
            "pre_window",
            "post_window",
            "window",
            "exclude_transitional_controls",
        }
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"Unknown design keys {unknown}; allowed: {sorted(known)}.")
        dtype = str(data.get("type", "absorbing_binary")).strip().lower()
        win = data.get("window") or {}
        treated = data.get("treated_value", data.get("binding_value", 2))
        trans = data.get("transitional_value", 1 if dtype != "none" else None)
        trt_col = data.get("treatment_col", "Regime" if dtype in ("absorbing_binary", "on_off") else None)
        return cls(
            type=dtype,
            treatment_col=trt_col,
            dose_col=data.get("dose_col"),
            treated_value=treated,
            transitional_value=trans,
            pre_window=int(data.get("pre_window", win.get("pre", 3))),
            post_window=int(data.get("post_window", win.get("post", 2))),
            exclude_transitional_controls=bool(data.get("exclude_transitional_controls", False)),
        )


@dataclass
class StudySpec:
    """
    Validated specification for a CausaTerra study.

    Only `unit_col` (and `time_col` when longitudinal) is universally required; `sector_col`,
    `jurisdiction_col`, and treatment/dose columns are required only when used by `design` or
    an entry in `analyses`.
    """

    # Paths & identity
    study_name: str | None = None
    panel_path: str | None = None
    out_dir: str = "outputs"
    config_path: str | None = None

    # Panel keys (`time_col`, `sector_col`, `jurisdiction_col`, `regime_col` may be None)
    unit_col: str = "ticker"
    time_col: str | None = "year"
    sector_col: str | None = "sector"
    jurisdiction_col: str | None = "jurisdiction"
    cluster_secondary_col: str | None = "ticker"
    bootstrap_cluster_col: str | None = "jurisdiction"
    regime_col: str | None = "Regime"

    # Legacy staggered cohort fields (synchronized with `design` when `design` is absorbing_binary)
    binding_value: int = 2
    transitional_value: int = 1
    pre_window: int = 3
    post_window: int = 2
    exclude_transitional_controls: bool = False

    # Pluggable StudySpec v2 design (`None` -> defaults to absorbing_binary from flat fields)
    design: DesignSpec | dict[str, Any] | None = None
    packs: list[str] = field(default_factory=list)

    # Controls, adapters, metrics
    controls: list[str] = field(default_factory=list)
    adapters: list[str] = field(default_factory=list)
    metrics: list[str] = field(default_factory=list)

    # Tables & warehouse extraction
    preset: str | None = None
    preset_options: dict[str, Any] = field(default_factory=dict)
    analyses: list[dict[str, Any]] = field(default_factory=list)
    extract: dict[str, Any] = field(default_factory=dict)

    # Bootstrap & export
    reps: int = 999
    seed: int = 42
    export_formats: list[str] = field(default_factory=lambda: ["csv", "md", "tex"])

    def __post_init__(self) -> None:
        self.validate()

    def resolved_design(self) -> DesignSpec:
        """Return the resolved `DesignSpec` for this study."""
        if isinstance(self.design, DesignSpec):
            return self.design
        if isinstance(self.design, dict):
            return DesignSpec.from_dict(self.design)
        if self.regime_col is None:
            return DesignSpec(type="none", treatment_col=None, transitional_value=None)
        return DesignSpec(
            type="absorbing_binary",
            treatment_col=self.regime_col,
            treated_value=self.binding_value,
            transitional_value=self.transitional_value,
            pre_window=self.pre_window,
            post_window=self.post_window,
            exclude_transitional_controls=self.exclude_transitional_controls,
        )

    def validate(self) -> None:
        """Validate panel keys, design/cohort windows, bootstrap settings, export formats and analyses."""
        if not isinstance(self.unit_col, str) or not self.unit_col.strip():
            raise ValueError("StudySpec.unit_col must be a non-empty string.")
        for opt_col in ("time_col", "sector_col", "jurisdiction_col", "regime_col"):
            val = getattr(self, opt_col)
            if val is not None and (not isinstance(val, str) or not val.strip()):
                raise ValueError(f"StudySpec.{opt_col} must be a non-empty string or None.")

        if self.design is not None:
            d = DesignSpec.from_dict(self.design)
            self.design = d
            if d.type in ("absorbing_binary", "on_off"):
                self.regime_col = d.treatment_col
                self.binding_value = int(d.treated_value) if isinstance(d.treated_value, int) else self.binding_value
                if isinstance(d.transitional_value, int):
                    self.transitional_value = d.transitional_value
                self.pre_window = d.pre_window
                self.post_window = d.post_window
                self.exclude_transitional_controls = d.exclude_transitional_controls
            elif d.type == "none":
                self.regime_col = None
        else:
            # Validate flat staggered fields via DesignSpec when regime_col is active
            _ = self.resolved_design()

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

        for name in ("controls", "adapters", "metrics", "packs"):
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
        Build a validated StudySpec from a flat dictionary, the legacy `identifiers` /
        `stacked_did` layout, or the StudySpec v2 `study` / `panel` / `design` / `outputs` layout.
        """
        if not isinstance(data, dict):
            raise ValueError("StudySpec.from_dict expects a dictionary.")

        known = {f for f in cls.__dataclass_fields__} | {
            "study",
            "panel",
            "identifiers",
            "stacked_did",
            "outputs",
        }
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(
                f"Unknown StudySpec keys {unknown}. Outcomes and other table settings belong in "
                "`analyses` or `preset_options`."
            )

        study_blk = data.get("study") or {}
        if not isinstance(study_blk, dict):
            study_blk = {"name": str(study_blk)}

        raw_panel = data.get("panel")
        panel_blk: dict[str, Any] = raw_panel if isinstance(raw_panel, dict) else {}
        panel_path_val = data.get(
            "panel_path",
            raw_panel if isinstance(raw_panel, (str, Path)) else panel_blk.get("path"),
        )

        def _col_from_v2(val: Any, default: Any) -> Any:
            if val is None:
                return None
            if isinstance(val, dict):
                return val.get("col", default)
            return val

        ident = data.get("identifiers", {}) or {}
        sd = data.get("stacked_did", {}) or {}
        outputs_blk = data.get("outputs", {}) or {}
        cluster_blk = panel_blk.get("cluster", {}) if isinstance(panel_blk.get("cluster"), dict) else {}

        unit_default = _col_from_v2(panel_blk["unit"], "ticker") if "unit" in panel_blk else ident.get("unit", "ticker")
        time_default = _col_from_v2(panel_blk["time"], "year") if "time" in panel_blk else ident.get("time", "year")
        sector_default = (
            _col_from_v2(panel_blk["sector"], "sector")
            if "sector" in panel_blk
            else ident.get("sector", None if ("unit" in panel_blk and "sector" not in data) else "sector")
        )
        jur_default = cluster_blk.get(
            "primary",
            ident.get("cluster_primary", None if ("unit" in panel_blk and "cluster" not in panel_blk) else "jurisdiction"),
        )
        sec_cl_default = cluster_blk.get("secondary", ident.get("cluster_secondary", unit_default))
        boot_cl_default = cluster_blk.get("bootstrap", ident.get("bootstrap_cluster", jur_default or unit_default))

        def _list(key: str) -> list:
            return [v for v in (data.get(key) or []) if not (isinstance(v, str) and not v.strip())]

        design_arg = data.get("design")

        kwargs: dict[str, Any] = {
            "study_name": data.get("study_name", study_blk.get("name")),
            "panel_path": str(panel_path_val) if panel_path_val is not None else None,
            "out_dir": str(data.get("out_dir", outputs_blk.get("dir", "outputs"))),
            "config_path": str(config_path) if config_path is not None else data.get("config_path"),
            "unit_col": data["unit_col"] if "unit_col" in data else unit_default,
            "time_col": data["time_col"] if "time_col" in data else time_default,
            "sector_col": data["sector_col"] if "sector_col" in data else sector_default,
            "jurisdiction_col": data["jurisdiction_col"] if "jurisdiction_col" in data else jur_default,
            "cluster_secondary_col": (
                data["cluster_secondary_col"] if "cluster_secondary_col" in data else sec_cl_default
            ),
            "bootstrap_cluster_col": (
                data["bootstrap_cluster_col"] if "bootstrap_cluster_col" in data else boot_cl_default
            ),
            "regime_col": (
                data["regime_col"]
                if "regime_col" in data
                else sd.get("treatment_col", None if (isinstance(design_arg, dict) and design_arg.get("type") == "none") else "Regime")
            ),
            "binding_value": int(data.get("binding_value", sd.get("binding_value", 2))),
            "transitional_value": int(data.get("transitional_value", sd.get("transitional_value", 1))),
            "pre_window": int(data.get("pre_window", sd.get("pre_window", 3))),
            "post_window": int(data.get("post_window", sd.get("post_window", 2))),
            "exclude_transitional_controls": bool(
                data.get("exclude_transitional_controls", sd.get("exclude_transitional_controls", False))
            ),
            "design": design_arg,
            "packs": [str(p).strip() for p in _list("packs")],
            "controls": [str(c).strip() for c in _list("controls")],
            "adapters": [str(a).strip() for a in _list("adapters")],
            "metrics": [str(m).strip() for m in _list("metrics")],
            "preset": data.get("preset"),
            "preset_options": dict(data.get("preset_options") or {}),
            "analyses": list(data.get("analyses") or []),
            "extract": dict(data.get("extract") or {}),
            "reps": int(data.get("reps", study_blk.get("reps", sd.get("bootstrap_reps", 999)))),
            "seed": int(data.get("seed", study_blk.get("seed", sd.get("seed", 42)))),
            "export_formats": list(data.get("export_formats", outputs_blk.get("formats", ["csv", "md", "tex"]))),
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


__all__ = ["DesignSpec", "StudySpec", "VALID_DESIGN_TYPES", "VALID_EXPORT_FORMATS"]
