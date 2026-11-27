"""Zero-dependency fault-injection runtime for the subprocess runner.

This mirrors the semantics of ``agentlab.engine.fault_injection`` (matching,
``times`` limiting, monotonic ``call_index`` guard, Toxiproxy-style jitter)
but is reimplemented here **without any AgentLab imports** — the runner must
stay importable inside the target project's venv.

Why class-level patching (and not the ``fault_hook`` configurable)?

    Import-mode fault injection relies on the *target agent's nodes* calling
    ``hook.on_model_call(...)`` / ``hook.on_tool_call(...)`` themselves (the
    demo agent does this).  A real, AgentLab-unaware target (e.g. 随食出发)
    never calls any hook, so spawn-mode injection must intercept calls from
    the outside.  LangChain's two stable public base classes give us exactly
    the right granularity:

        * ``langchain_core.language_models.BaseChatModel.ainvoke/invoke``
          → MODEL layer (model identified via ``self.model_name``)
        * ``langchain_core.tools.BaseTool.ainvoke/invoke``
          → TOOL layer (tool identified via ``self.name``)

    Agents that call ``model.ainvoke(...)`` / ``tool.ainvoke(...)`` — the
    universal LangChain idiom — are intercepted with zero code changes.

Run-kind semantics (aligned with the import-mode adapter contract):

    * ``FAULTED``   — injected errors propagate; the run is expected to fail.
    * ``MITIGATED`` — an injected *error* is followed by ONE automatic retry
      of the real call after a short backoff (the ``times`` limit guarantees
      the retry itself is not re-faulted); the run is expected to recover.
      Delay faults pass through unchanged in both kinds (the real call still
      happens — that is what makes a timeout observable).

Audit events are appended to a caller-owned list as plain dicts and travel
back to the worker inside the stdout JSON blob (``events``), mirroring the
FAULT_HIT / recovery audit trail of import mode.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from typing import Any

# ---------------------------------------------------------------------------
# Plan parsing (plain dicts only — matches FaultSpec.model_dump(mode="json"))
# ---------------------------------------------------------------------------

VALID_LAYERS = {"model", "tool", "retrieval"}
VALID_TYPES = {
    "timeout", "rate_limit", "connection_error", "invalid_output",
    "http_error", "empty_result", "bad_fields", "delay",
    "empty", "wrong", "duplicate", "stale",
}


def parse_fault_plan(raw: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Validate and normalize a serialized FaultPlan into a list of fault dicts.

    Raises ``ValueError`` with a crisp message on any malformed entry so the
    runner's error blob pinpoints the bad fault instead of failing mid-run.
    """
    if raw is None:
        return []
    faults = raw.get("faults")
    if not isinstance(faults, list):
        raise ValueError("fault plan must be an object with a 'faults' list")
    parsed: list[dict[str, Any]] = []
    for i, spec in enumerate(faults):
        if not isinstance(spec, dict):
            raise ValueError(f"faults[{i}] must be an object")
        layer = spec.get("layer")
        ftype = spec.get("type")
        if layer not in VALID_LAYERS:
            raise ValueError(f"faults[{i}].layer invalid: {layer!r}")
        if ftype not in VALID_TYPES:
            raise ValueError(f"faults[{i}].type invalid: {ftype!r}")
        target = spec.get("target") or {}
        if not isinstance(target, dict):
            raise ValueError(f"faults[{i}].target must be an object")
        parsed.append(spec)
    return parsed


# ---------------------------------------------------------------------------
# Runtime state + decision logic (mirrors FaultInjectionEngine)
# ---------------------------------------------------------------------------

class FaultRuntime:
    """Decides whether an intercepted call should be faulted, and how."""

    def __init__(self, faults: list[dict[str, Any]], run_kind: str, thread_id: str | None) -> None:
        self.faults = faults
        self.run_kind = run_kind
        self.thread_id = thread_id
        self._times_injected: dict[str, int] = {}
        self._last_fired: dict[str, int] = {}
        self._call_counters: dict[tuple[str, str], int] = {}

    def next_call_index(self, layer: str, name: str) -> int:
        key = (layer, name)
        idx = self._call_counters.get(key, 0)
        self._call_counters[key] = idx + 1
        return idx

    def decide(self, layer: str, name: str) -> dict[str, Any] | None:
        """Return the first matching fault still allowed to fire, else None.

        ``call_index`` counts EVERY intercepted call on (layer, name) —
        mirroring ``RunCallTracker`` semantics so ``target.call_index = N``
        means "only the (N+1)th matching call".
        """
        ci = self.next_call_index(layer, name)
        for spec in self.faults:
            if spec.get("layer") != layer:
                continue
            target = spec.get("target") or {}
            # thread_id filter — spawn runs own a fresh thread, only faults
            # without a thread restriction (or matching this one) apply.
            if target.get("thread_id") is not None and target["thread_id"] != self.thread_id:
                continue
            # Node filter is not observable from outside the graph — a fault
            # that requires a specific node never matches in spawn mode
            # (documented v1 limitation; tool/model filters cover the
            # practical cases).
            if target.get("node") is not None:
                continue
            tname = target.get(layer)
            if tname is not None and name != tname:
                continue
            tci = target.get("call_index")
            if tci is not None and ci != tci:
                continue
            fid = spec.get("id") or f"{layer}:{spec.get('type')}"
            times = spec.get("times", 1)
            already = self._times_injected.get(fid, 0)
            if already >= times:
                continue
            last = self._last_fired.get(fid)
            if last is not None and ci <= last:
                continue
            self._times_injected[fid] = already + 1
            self._last_fired[fid] = ci
            decision = dict(spec)
            decision["_fault_id"] = fid
            decision["_call_index"] = ci
            return decision
        return None

    def hit_event(self, decision: dict[str, Any], layer: str, name: str) -> dict[str, Any]:
        return {
            "event_type": "fault_hit",
            "fault_id": decision["_fault_id"],
            "layer": layer,
            "type": decision.get("type"),
            "target": name,
            "call_index": decision["_call_index"],
            "run_kind": self.run_kind,
        }

    @property
    def total_injected(self) -> int:
        return sum(self._times_injected.values())


# ---------------------------------------------------------------------------
# Applied-fault semantics (mirrors InjectedFault construction)
# ---------------------------------------------------------------------------

def _effective_delay(decision: dict[str, Any]) -> int:
    delay = decision.get("delay_ms") or 0
    jitter = decision.get("jitter_ms") or 0
    if jitter > 0:
        delay += random.randint(-jitter, jitter)
    return max(0, delay)


def build_action(decision: dict[str, Any], default_delay_ms: int) -> dict[str, Any]:
    """Map a fault dict to an actionable spec: {action, delay_ms, error, ...}.

    Mirrors ``FaultInjectionEngine._build_injected_fault`` — model faults fall
    back to their tool-layer sibling types so ``timeout``/``delay`` work on
    both layers with one code path.
    """
    ftype = decision.get("type")
    layer = decision.get("layer")

    if ftype in ("timeout",):
        return {"action": "delay", "delay_ms": _effective_delay({**decision, "delay_ms": decision.get("delay_ms") or default_delay_ms})}
    if ftype in ("delay",):
        return {"action": "delay", "delay_ms": _effective_delay({**decision, "delay_ms": decision.get("delay_ms") or default_delay_ms})}
    if ftype in ("rate_limit", "connection_error", "bad_fields"):
        msgs = {
            "rate_limit": "Rate limit exceeded (429)",
            "connection_error": "Connection reset by peer",
            "bad_fields": "Tool returned malformed fields",
        }
        return {"action": "error", "error": RuntimeError(decision.get("error_message") or msgs[ftype])}
    if ftype == "http_error":
        status = decision.get("status_code") or 500
        body = decision.get("error_message") or "Internal Server Error"
        return {"action": "error", "error": RuntimeError(f"HTTP {status}: {body}")}
    if ftype in ("empty_result", "empty"):
        return {"action": "empty"}
    if ftype in ("invalid_output", "wrong", "duplicate", "stale"):
        schema = decision.get("invalid_output_schema") or {}
        payloads = {
            "invalid_output": schema or {"garbage": True},
            "wrong": {"retrieval": "wrong", "documents": schema.get("documents", ["wrong-doc-1", "wrong-doc-2"])},
            "duplicate": {"retrieval": "duplicate", "documents": schema.get("documents", ["dup-doc"] * 3)},
            "stale": {"retrieval": "stale", "documents": schema.get("documents", ["stale-doc"]), "stale": True},
        }
        return {"action": "invalid", "output": payloads[ftype]}
    # Unknown type — degrade to a plain error so the fault is never silently
    # swallowed (an unnoticed no-op fault would corrupt experiment results).
    return {"action": "error", "error": RuntimeError(f"unknown fault type {ftype!r} (layer={layer})")}


# ---------------------------------------------------------------------------
# Class-level patching of LangChain's two stable entrypoints
# ---------------------------------------------------------------------------

_MODEL_RETRY_BACKOFF_S = 1.0  # MITIGATED: wait before the one automatic retry


def install_fault_patches(
    runtime: FaultRuntime,
    events: list[dict[str, Any]],
) -> callable:  # noqa: ANN201 — returns an uninstall callable
    """Patch ``BaseChatModel`` / ``BaseTool`` invoke paths and return an undo fn.

    Raises ``RuntimeError`` if ``langchain_core`` is missing — a FAULTED /
    MITIGATED run is pointless without the interception points, and failing
    loudly beats silently running a CLEAN-equivalent.
    """
    try:
        from langchain_core.language_models import BaseChatModel
        from langchain_core.tools import BaseTool
    except ImportError as exc:  # pragma: no cover — target venv without LC
        raise RuntimeError(
            "spawn fault injection requires langchain_core in the target venv "
            f"({exc}); install the target project's dependencies or use CLEAN"
        ) from exc

    from langchain_core.messages import AIMessage

    def _model_name(obj: Any) -> str:
        return getattr(obj, "model_name", None) or type(obj).__name__

    def _tool_name(obj: Any) -> str:
        return getattr(obj, "name", None) or type(obj).__name__

    def _intercept(layer: str, name: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Decide + build the fault; append the audit event on a hit."""
        decision = runtime.decide(layer, name)
        if decision is None:
            return None, None
        events.append(runtime.hit_event(decision, layer, name))
        return decision, build_action(decision, default_delay_ms=30_000 if layer == "model" else 5_000)

    # --- async paths (what LangGraph agents actually use) -------------------

    _orig_model_ainvoke = BaseChatModel.ainvoke

    async def _patched_model_ainvoke(self: Any, input: Any, config: Any = None, **kwargs: Any) -> Any:  # noqa: ANN001
        decision, action = _intercept("model", _model_name(self))
        if decision is None:
            return await _orig_model_ainvoke(self, input, config, **kwargs)
        if action["action"] == "delay":
            await asyncio.sleep(action["delay_ms"] / 1000.0)
            return await _orig_model_ainvoke(self, input, config, **kwargs)
        if action["action"] == "invalid":
            return AIMessage(content=json.dumps(action["output"], ensure_ascii=False, default=str))
        # action == "error"
        events.append({"event_type": "fault_error", "fault_id": decision["_fault_id"],
                       "error": str(action["error"]), "target": _model_name(self)})
        if runtime.run_kind == "MITIGATED":
            await asyncio.sleep(_MODEL_RETRY_BACKOFF_S)
            events.append({"event_type": "recovery_retry", "fault_id": decision["_fault_id"],
                           "target": _model_name(self), "action": "retry_once"})
            return await _orig_model_ainvoke(self, input, config, **kwargs)
        raise action["error"]

    _orig_tool_ainvoke = BaseTool.ainvoke

    async def _patched_tool_ainvoke(self: Any, input: Any, config: Any = None, **kwargs: Any) -> Any:  # noqa: ANN001
        decision, action = _intercept("tool", _tool_name(self))
        if decision is None:
            return await _orig_tool_ainvoke(self, input, config, **kwargs)
        if action["action"] == "delay":
            await asyncio.sleep(action["delay_ms"] / 1000.0)
            return await _orig_tool_ainvoke(self, input, config, **kwargs)
        if action["action"] == "empty":
            return ""
        events.append({"event_type": "fault_error", "fault_id": decision["_fault_id"],
                       "error": str(action["error"]), "target": _tool_name(self)})
        if runtime.run_kind == "MITIGATED":
            await asyncio.sleep(_MODEL_RETRY_BACKOFF_S)
            events.append({"event_type": "recovery_retry", "fault_id": decision["_fault_id"],
                           "target": _tool_name(self), "action": "retry_once"})
            return await _orig_tool_ainvoke(self, input, config, **kwargs)
        raise action["error"]

    # --- sync paths (kept symmetric; sleep via time.sleep) -------------------

    _orig_model_invoke = BaseChatModel.invoke

    def _patched_model_invoke(self: Any, input: Any, config: Any = None, **kwargs: Any) -> Any:  # noqa: ANN001
        decision, action = _intercept("model", _model_name(self))
        if decision is None:
            return _orig_model_invoke(self, input, config, **kwargs)
        if action["action"] == "delay":
            time.sleep(action["delay_ms"] / 1000.0)
            return _orig_model_invoke(self, input, config, **kwargs)
        if action["action"] == "invalid":
            return AIMessage(content=json.dumps(action["output"], ensure_ascii=False, default=str))
        if runtime.run_kind == "MITIGATED":
            time.sleep(_MODEL_RETRY_BACKOFF_S)
            events.append({"event_type": "recovery_retry", "fault_id": decision["_fault_id"],
                           "target": _model_name(self), "action": "retry_once"})
            return _orig_model_invoke(self, input, config, **kwargs)
        raise action["error"]

    _orig_tool_invoke = BaseTool.invoke

    def _patched_tool_invoke(self: Any, input: Any, config: Any = None, **kwargs: Any) -> Any:  # noqa: ANN001
        decision, action = _intercept("tool", _tool_name(self))
        if decision is None:
            return _orig_tool_invoke(self, input, config, **kwargs)
        if action["action"] == "delay":
            time.sleep(action["delay_ms"] / 1000.0)
            return _orig_tool_invoke(self, input, config, **kwargs)
        if action["action"] == "empty":
            return ""
        if runtime.run_kind == "MITIGATED":
            time.sleep(_MODEL_RETRY_BACKOFF_S)
            events.append({"event_type": "recovery_retry", "fault_id": decision["_fault_id"],
                           "target": _tool_name(self), "action": "retry_once"})
            return _orig_tool_invoke(self, input, config, **kwargs)
        raise action["error"]

    BaseChatModel.ainvoke = _patched_model_ainvoke  # type: ignore[method-assign]
    BaseChatModel.invoke = _patched_model_invoke    # type: ignore[method-assign]
    BaseTool.ainvoke = _patched_tool_ainvoke        # type: ignore[method-assign]
    BaseTool.invoke = _patched_tool_invoke          # type: ignore[method-assign]

    def _uninstall() -> None:
        BaseChatModel.ainvoke = _orig_model_ainvoke  # type: ignore[method-assign]
        BaseChatModel.invoke = _orig_model_invoke    # type: ignore[method-assign]
        BaseTool.ainvoke = _orig_tool_ainvoke        # type: ignore[method-assign]
        BaseTool.invoke = _orig_tool_invoke          # type: ignore[method-assign]

    return _uninstall


def summarize_faults(
    run_kind: str,
    events: list[dict[str, Any]],
    run_success: bool,
) -> dict[str, Any]:
    """Build the ``fault_injection`` summary the worker persists on the run.

    Shape mirrors the import-mode metadata contract:
    ``{faults_injected, recovered, propagated, error}``.
    """
    hits = [e for e in events if e.get("event_type") == "fault_hit"]
    retries = [e for e in events if e.get("event_type") == "recovery_retry"]
    propagated = not run_success
    recovered = (
        run_kind == "MITIGATED" and bool(hits) and not propagated and bool(retries)
    )
    return {
        "faults_injected": len(hits),
        "recovered": recovered if run_kind != "CLEAN" else None,
        "propagated": propagated,
        "error": None if run_success else "(graph raised after fault injection)",
    }
