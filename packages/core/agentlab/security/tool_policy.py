"""Experiment-level tool allowlist / denylist.

平台默认拒绝具有真实副作用的写操作工具，避免评测过程修改外部系统。
策略在 ``LangGraphFaultHook.on_tool_call`` 里于故障决策之前执行，因此
被拒绝的调用既不会真正执行，也不会被故障注入掩盖。

优先级：
    1. ``denied`` 命中 → 拒绝
    2. 显式 ``allowed`` 非空且未命中 → 拒绝
    3. 名称命中写操作模式且 ``deny_write_tools=True`` → 拒绝
    4. 其余放行
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

# 常见写操作 / 高危动作；按单词边界匹配，避免误伤 search_writer 之类
_WRITE_ACTION = re.compile(
    r"(?:^|[_\-. ])"
    r"(delete|remove|write|update|create|insert|upsert|drop|truncate|"
    r"exec|execute|shell|terminal|sql|post|put|patch|upload|send|"
    r"pay|transfer|refund|publish|deploy|destroy)"
    r"(?:$|[_\-. ])",
    re.IGNORECASE,
)

DEFAULT_READ_TOOLS = frozenset({"search_pois", "lookup_documents"})


class ToolNotAllowedError(RuntimeError):
    """Raised when an agent tries to call a tool outside the allowlist."""

    def __init__(self, tool: str, reason: str) -> None:
        super().__init__(f"tool '{tool}' is not allowed: {reason}")
        self.tool = tool
        self.reason = reason


def is_write_tool(tool_name: str) -> bool:
    """Return True when a tool name looks like a state-changing operation."""
    return bool(_WRITE_ACTION.search(tool_name))


@dataclass(frozen=True)
class ToolPolicy:
    """Allowlist / denylist evaluated before each tool call."""

    allowed: frozenset[str] = field(default_factory=frozenset)
    denied: frozenset[str] = field(default_factory=frozenset)
    deny_write_tools: bool = True
    default_allow: bool = True

    def check(self, tool: str) -> None:
        """Raise :class:`ToolNotAllowedError` when the call must be blocked."""
        if tool in self.denied:
            raise ToolNotAllowedError(tool, "denied by experiment denylist")

        if self.allowed and tool not in self.allowed:
            raise ToolNotAllowedError(tool, "not in experiment allowlist")

        if self.deny_write_tools and is_write_tool(tool):
            raise ToolNotAllowedError(tool, "write-side-effect tools are disabled")

        if not self.default_allow and tool not in self.allowed:
            raise ToolNotAllowedError(tool, "default-deny policy")

    def is_allowed(self, tool: str) -> bool:
        try:
            self.check(tool)
        except ToolNotAllowedError:
            return False
        return True

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def from_config(
        cls,
        allowlist: Iterable[str] | str | None = None,
        denylist: Iterable[str] | str | None = None,
        *,
        deny_write_tools: bool = True,
        default_allow: bool = True,
    ) -> ToolPolicy:
        """Build a policy from comma-separated strings or iterables."""
        return cls(
            allowed=_as_set(allowlist),
            denied=_as_set(denylist),
            deny_write_tools=deny_write_tools,
            default_allow=default_allow,
        )


def _as_set(value: Iterable[str] | str | None) -> frozenset[str]:
    if value is None:
        return frozenset()
    items = value.split(",") if isinstance(value, str) else value
    return frozenset(item.strip() for item in items if str(item).strip())


__all__ = [
    "DEFAULT_READ_TOOLS",
    "ToolNotAllowedError",
    "ToolPolicy",
    "is_write_tool",
]
