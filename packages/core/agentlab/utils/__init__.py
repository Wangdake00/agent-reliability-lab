"""Utility helpers — logging, timing, hashing, etc."""

from __future__ import annotations

import hashlib
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator

import structlog

logger = structlog.stdlib.get_logger()


# ---------------------------------------------------------------------------
# Timing
# ---------------------------------------------------------------------------

def now_ms() -> int:
    """Monotonic millisecond clock for duration measurements."""
    return int(time.monotonic() * 1000)


def wall_ms() -> int:
    """Wall-clock millisecond timestamp."""
    return int(time.time() * 1000)


# ---------------------------------------------------------------------------
# Hashing
# ---------------------------------------------------------------------------

def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Structured logging init
# ---------------------------------------------------------------------------

def setup_logging(level: str = "INFO") -> None:
    """Configure structlog for JSON output in production, pretty in dev."""
    import logging as std_logging

    processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.StackInfoRenderer(),
        structlog.dev.set_exc_info,
        structlog.processors.TimeStamper(fmt="iso"),
    ]

    # Pretty for dev, JSON for prod
    if level.upper() != "DEBUG":
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer())

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(std_logging, level.upper(), std_logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
