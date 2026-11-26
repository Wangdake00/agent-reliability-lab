"""Experiment budget enforcement.

预算保存在 ``experiment.metadata["budget"]``，因此无需数据库迁移。
Worker 在展开 run 之后、执行每个 run 之前检查；超限后剩余 run 置为
``cancelled``，实验置为 ``cancelled`` 并记录原因。

支持四个维度：
    * ``max_runs``              最多执行的 run 数
    * ``max_cost_usd``          累计成本上限
    * ``max_duration_seconds``  累计运行时长上限
    * ``max_tokens``            累计 token 上限（输入 + 输出）
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Budget:
    """Immutable experiment budget; ``None`` means the dimension is unlimited."""

    max_runs: int | None = None
    max_cost_usd: float | None = None
    max_duration_seconds: float | None = None
    max_tokens: int | None = None

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> Budget | None:
        """Parse ``experiment.metadata["budget"]``; empty/None → no budget."""
        if not data:
            return None

        def _int(key: str) -> int | None:
            value = data.get(key)
            return int(value) if value is not None else None

        def _float(key: str) -> float | None:
            value = data.get(key)
            return float(value) if value is not None else None

        budget = cls(
            max_runs=_int("max_runs"),
            max_cost_usd=_float("max_cost_usd"),
            max_duration_seconds=_float("max_duration_seconds"),
            max_tokens=_int("max_tokens"),
        )
        if all(
            value is None
            for value in (
                budget.max_runs,
                budget.max_cost_usd,
                budget.max_duration_seconds,
                budget.max_tokens,
            )
        ):
            return None
        return budget

    @classmethod
    def from_settings(
        cls,
        settings: Any,
        experiment_metadata: Mapping[str, Any] | None = None,
    ) -> Budget | None:
        """Experiment-level budget wins; otherwise fall back to global defaults."""
        explicit = cls.from_mapping((experiment_metadata or {}).get("budget"))
        if explicit is not None:
            return explicit
        return cls.from_mapping(
            {
                "max_runs": getattr(settings, "default_max_runs", None),
                "max_cost_usd": getattr(settings, "default_max_cost_usd", None),
                "max_duration_seconds": getattr(settings, "default_max_duration_seconds", None),
                "max_tokens": getattr(settings, "default_max_tokens", None),
            }
        )


@dataclass
class BudgetUsage:
    """Running totals consumed by an experiment."""

    runs_started: int = 0
    cost_usd: float = 0.0
    duration_seconds: float = 0.0
    tokens: int = 0


@dataclass
class BudgetDecision:
    """Whether the next run may start, plus the violated dimensions."""

    allowed: bool
    exceeded: list[str] = field(default_factory=list)

    @property
    def reason(self) -> str | None:
        if self.allowed:
            return None
        return "budget exceeded: " + ", ".join(self.exceeded)


class BudgetTracker:
    """Mutates :class:`BudgetUsage` and answers ``can_start`` / ``record``."""

    def __init__(self, budget: Budget | None, usage: BudgetUsage | None = None) -> None:
        self.budget = budget
        self.usage = usage or BudgetUsage()

    def can_start(self) -> BudgetDecision:
        """Check whether one more run fits within the budget."""
        if self.budget is None:
            return BudgetDecision(allowed=True)

        exceeded: list[str] = []
        b = self.budget
        if b.max_runs is not None and self.usage.runs_started + 1 > b.max_runs:
            exceeded.append(f"max_runs={b.max_runs}")
        if b.max_cost_usd is not None and self.usage.cost_usd >= b.max_cost_usd:
            exceeded.append(f"max_cost_usd={b.max_cost_usd}")
        if (
            b.max_duration_seconds is not None
            and self.usage.duration_seconds >= b.max_duration_seconds
        ):
            exceeded.append(f"max_duration_seconds={b.max_duration_seconds}")
        if b.max_tokens is not None and self.usage.tokens >= b.max_tokens:
            exceeded.append(f"max_tokens={b.max_tokens}")

        return BudgetDecision(allowed=not exceeded, exceeded=exceeded)

    def mark_started(self) -> None:
        self.usage.runs_started += 1

    def record(
        self,
        *,
        duration_ms: int | float | None = 0,
        cost_usd: float | None = 0.0,
        input_tokens: int | None = 0,
        output_tokens: int | None = 0,
    ) -> None:
        """Accumulate one finished run's usage."""
        self.usage.duration_seconds += float(duration_ms or 0) / 1000.0
        self.usage.cost_usd += float(cost_usd or 0.0)
        self.usage.tokens += int(input_tokens or 0) + int(output_tokens or 0)

    def snapshot(self) -> dict[str, Any]:
        """JSON-friendly usage snapshot for experiment metadata / reports."""
        return {
            "runs_started": self.usage.runs_started,
            "cost_usd": round(self.usage.cost_usd, 6),
            "duration_seconds": round(self.usage.duration_seconds, 3),
            "tokens": self.usage.tokens,
        }


__all__ = [
    "Budget",
    "BudgetDecision",
    "BudgetTracker",
    "BudgetUsage",
]
