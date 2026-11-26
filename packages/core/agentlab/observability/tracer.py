"""Langfuse-backed tracer for AgentLab.

Reference: langfuse/langfuse official Python SDK.
    from langfuse import Langfuse
    langfuse = Langfuse(public_key=..., secret_key=..., host=...)

Mapping (per reference list):
    Experiment  → session   (session_id = experiment.id)
    Run         → trace     (trace name = run.run_kind, metadata = case info)
    node/tool   → span      (span name = node or tool name)

The tracer is a thin, degrade-safe wrapper.  All public methods swallow
exceptions and simply log a warning — tracing is best-effort, never a
hard dependency.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Any, AsyncIterator

import structlog

from agentlab.config import Settings, get_settings

log = structlog.get_logger(__name__)


class AgentLabTracer:
    """Best-effort Langfuse tracer.  No-ops gracefully when unconfigured."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._client: Any = None
        self._configure()

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def _configure(self) -> None:
        s = self._settings
        if not (s.langfuse_public_key and s.langfuse_secret_key):
            log.info("langfuse disabled: missing public/secret key")
            return
        try:
            from langfuse import Langfuse  # type: ignore

            self._client = Langfuse(
                public_key=s.langfuse_public_key,
                secret_key=s.langfuse_secret_key,
                host=s.langfuse_host,
            )
            log.info("langfuse configured", host=s.langfuse_host)
        except Exception as exc:  # noqa: BLE001 - degrade-safe
            log.warning("langfuse init failed, tracing disabled", error=str(exc))
            self._client = None

    @property
    def enabled(self) -> bool:
        return self._client is not None

    # ------------------------------------------------------------------
    # Experiment / session
    # ------------------------------------------------------------------

    def start_experiment(self, experiment_id: str, name: str) -> None:
        """Register the experiment as a Langfuse session."""
        if not self._client:
            return
        try:
            self._client.session = experiment_id  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            log.warning("langfuse start_experiment failed", error=str(exc))

    # ------------------------------------------------------------------
    # Run / trace
    # ------------------------------------------------------------------

    def start_run_trace(
        self,
        *,
        run_id: str,
        run_kind: str,
        case_id: str,
        experiment_id: str,
    ) -> Any:
        """Create a trace for one run.  Returns the trace handle (or None)."""
        if not self._client:
            return None
        try:
            return self._client.trace(
                id=run_id,
                name=f"run-{run_kind}",
                session_id=experiment_id,
                metadata={"case_id": case_id, "run_kind": run_kind},
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("langfuse start_run_trace failed", error=str(exc))
            return None

    def record_scores(
        self,
        trace: Any,
        scores: list[dict[str, Any]],
        *,
        trace_id: str | None = None,
    ) -> None:
        """Attach deterministic scores to the run's trace (best-effort)."""
        if not self._client or trace is None:
            return
        for score in scores:
            try:
                self._client.score(
                    trace_id=trace_id or getattr(trace, "id", None),
                    name=score.get("metric", "score"),
                    value=1.0 if score.get("passed") else 0.0,
                    comment=score.get("reason"),
                )
            except Exception as exc:  # noqa: BLE001 - tracing must never break runs
                log.warning("langfuse record_score failed", error=str(exc))
                return

    # ------------------------------------------------------------------
    # Span (node / tool / model)
    # ------------------------------------------------------------------

    @asynccontextmanager
    async def span(
        self,
        trace: Any,
        *,
        name: str,
        span_type: str = "node",
        metadata: dict[str, Any] | None = None,
    ) -> AsyncIterator[Any]:
        """Async context manager wrapping a node/tool/model call in a span.

        Yields the span handle (or a no-op placeholder) so callers can attach
        inputs/outputs.  Exceptions inside the block propagate to the caller
        (we don't swallow execution errors) but are also recorded on the span.
        """
        if trace is None or not self._client:
            yield None
            return
        span = None
        try:
            span = trace.span(
                name=name,
                span_type=span_type,
                metadata=metadata or {},
            )
            yield span
        except Exception as exc:  # noqa: BLE001
            if span is not None:
                try:
                    span.status_message = str(exc)
                    span.level = "ERROR"
                    span.end()
                except Exception:  # noqa: BLE001
                    pass
            raise
        else:
            try:
                if span is not None:
                    span.end()
            except Exception as exc:  # noqa: BLE001
                log.warning("langfuse span.end failed", error=str(exc))

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    def flush(self) -> None:
        if self._client is not None:
            try:
                self._client.flush()
            except Exception as exc:  # noqa: BLE001
                log.warning("langfuse flush failed", error=str(exc))


@lru_cache(maxsize=1)
def get_tracer() -> AgentLabTracer:
    """Return a singleton tracer (configured once from settings)."""
    return AgentLabTracer()
