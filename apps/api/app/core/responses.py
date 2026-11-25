"""Unified API response envelopes.

Reference: production-grade FastAPI skeleton convention — every endpoint
returns a consistent envelope so the web console can unwrap uniformly.

    {
      "code": 0,            # 0 = success, non-zero = business error
      "message": "ok",
      "data": <payload>
    }

Pagination uses PageResponse with ``items`` + ``total`` + ``page`` + ``size``.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class BizCode(IntEnum):
    """Business-level status codes (HTTP status is separate)."""

    SUCCESS = 0
    PARAM_ERROR = 1001
    VALIDATION_ERROR = 1002
    NOT_FOUND = 1003
    ALREADY_EXISTS = 1004
    CONFLICT = 1005
    EXPERIMENT_INVALID_STATE = 2001
    GATE_FAILED = 2002
    INTERNAL_ERROR = 5000


class Response(BaseModel, Generic[T]):
    """Standard success/error envelope."""

    code: int = BizCode.SUCCESS
    message: str = "ok"
    data: T | None = None


class PageResponse(BaseModel, Generic[T]):
    """Paginated list envelope."""

    code: int = BizCode.SUCCESS
    message: str = "ok"
    data: list[T] = []
    total: int = 0
    page: int = 1
    size: int = 20


def ok(data: Any = None, message: str = "ok") -> dict[str, Any]:
    return {"code": BizCode.SUCCESS, "message": message, "data": data}


def fail(code: BizCode, message: str, data: Any = None) -> dict[str, Any]:
    return {"code": int(code), "message": message, "data": data}
