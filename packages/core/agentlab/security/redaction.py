"""Data redaction for persisted experiment artifacts.

试验结果里的工具参数/输出可能包含用户隐私或凭据。Worker 在写入
``run_events.payload`` / ``runs.trajectory_summary`` 之前统一调用这里的
``redact_data``，保证数据库中不落敏感原文。

设计目标是**确定性、无第三方依赖**：正则覆盖常见 PII 与凭据格式，
递归处理 dict/list，键名命中敏感字段时整体替换。
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

# 键名命中即整体替换（不保留值）
_SENSITIVE_KEY = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|authorization|access[_-]?key)",
    re.IGNORECASE,
)

# 值级正则 — 顺序有意义：先替换更具体的凭据，再处理通用 key=value
_VALUE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # 邮箱
    (
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED:EMAIL]",
    ),
    # 中国大陆手机号（前后不能是数字）
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED:PHONE]"),
    # 18 位身份证号
    (
        re.compile(
            r"(?<!\d)\d{6}(?:19|20)\d{2}(?:0[1-9]|1[0-2])"
            r"(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
        ),
        "[REDACTED:ID_CARD]",
    ),
    # OpenAI 风格 key
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), "[REDACTED:API_KEY]"),
    # Bearer token
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{6,}"), "Bearer [REDACTED:TOKEN]"),
    # 通用 key=value / key: value 形式
    (
        re.compile(r"(?i)\b(api[_-]?key|token|secret)\s*[=:]\s*[^\s,;\"'}]+"),
        r"\1=[REDACTED]",
    ),
]


def redact_text(text: str) -> str:
    """Redact PII / credentials inside a single string."""
    out = text
    for pattern, replacement in _VALUE_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def redact_data(value: Any, *, enabled: bool = True) -> Any:
    """Recursively redact a JSON-serialisable value.

    ``enabled=False`` returns the input unchanged (useful for tests / opt-out).
    Dict keys matching :data:`_SENSITIVE_KEY` are replaced wholesale, so a
    nested token dict cannot leak through a partial value match.
    """
    if not enabled:
        return value

    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and _SENSITIVE_KEY.search(key):
                out[key] = REDACTED
            else:
                out[key] = redact_data(item, enabled=enabled)
        return out
    if isinstance(value, list):
        return [redact_data(item, enabled=enabled) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_data(item, enabled=enabled) for item in value)
    return value


__all__ = ["REDACTED", "redact_data", "redact_text"]
