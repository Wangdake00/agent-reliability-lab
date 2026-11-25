"""Quality gate configuration loader (self-built).

Reference list self-built item 4: CI gate threshold rules.
Loaded from ``config/quality_gate.yaml``; overridable via per-experiment
``quality_gate`` field on :class:`Experiment`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - yaml is a declared dependency
    yaml = None  # type: ignore


DEFAULT_GATE_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "quality_gate.yaml"


@dataclass
class QualityGateConfig:
    """Parsed quality-gate thresholds."""

    allow_new_failure: bool = False
    pass_rate_drop_max: float | None = 0.0
    recovery_rate_drop_max: float | None = 0.05
    propagation_rate_rise_max: float | None = 0.05
    flaky_rate_rise_max: float | None = 0.02
    p95_duration_increase_pct_max: float | None = 20.0
    cost_increase_pct_max: float | None = 20.0
    replay_consistency_min: float | None = 0.95

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "QualityGateConfig":
        gate = data.get("gate", data)
        return cls(
            allow_new_failure=bool(gate.get("allow_new_failure", False)),
            pass_rate_drop_max=gate.get("pass_rate_drop_max"),
            recovery_rate_drop_max=gate.get("recovery_rate_drop_max"),
            propagation_rate_rise_max=gate.get("propagation_rate_rise_max"),
            flaky_rate_rise_max=gate.get("flaky_rate_rise_max"),
            p95_duration_increase_pct_max=gate.get("p95_duration_increase_pct_max"),
            cost_increase_pct_max=gate.get("cost_increase_pct_max"),
            replay_consistency_min=gate.get("replay_consistency_min"),
        )


@lru_cache(maxsize=8)
def load_quality_gate(path: str | os.PathLike[str] | None = None) -> QualityGateConfig:
    """Load the gate config from YAML (cached)."""
    target = Path(path) if path else DEFAULT_GATE_CONFIG_PATH
    if yaml is None or not target.exists():
        return QualityGateConfig()  # defaults
    with target.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return QualityGateConfig.from_dict(data)
