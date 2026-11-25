"""Observability package — trace integration (Langfuse SDK).

Reference: langfuse/langfuse — use the official Python SDK directly; do
**not** build a trace platform.  Per the reference list, integration shape:
    * each Experiment  → one Langfuse session
    * each Run         → one Langfuse trace
    * each node/tool   → one Langfuse span

Degrade-safety (a hard requirement, per platform test "Langfuse 不可用时实验
仍能完成"): if the SDK isn't configured or a call fails, the tracer no-ops
and the experiment continues.  Tracing must never break execution.
"""

from agentlab.observability.tracer import AgentLabTracer, get_tracer

__all__ = ["AgentLabTracer", "get_tracer"]
