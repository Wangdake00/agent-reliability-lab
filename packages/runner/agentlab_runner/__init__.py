"""AgentLab subprocess runner shim.

A **zero-dependency** Python module that AgentLab worker spawns inside the
*target project's own venv* via::

    <target_python> -m agentlab_runner --factory pkg.mod:fn --case-input '{...}' ...

The runner deliberately does **not** import anything from AgentLab's own
packages — it runs entirely inside the target project's environment and uses
whichever langgraph/langchain stack that project installed.  Worker and runner
only communicate via a single JSON blob written to stdout between two marker
lines, so the two venvs' dependency pools never mix.

Usage on its own (handy for local debugging of a target agent)::

    python -m agentlab_runner \\
        --factory app.agents.graph:_build_graph \\
        --case-input '{"query": "推荐减脂餐"}' \\
        --run-kind CLEAN \\
        --kwargs '{}'

Output (on stdout)::

    ===AGENTLAB_RESULT_BEGIN===
    {"run_id": "...", "final_state": {...}, "trajectory_summary": {...}, "events": [...]}
    ===AGENTLAB_RESULT_END===
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

from .faults import FaultRuntime, install_fault_patches, parse_fault_plan, summarize_faults

# ---------------------------------------------------------------------------
# stdout marker contract — worker parses everything between these two lines.
# ---------------------------------------------------------------------------
_BEGIN = "===AGENTLAB_RESULT_BEGIN==="
_END = "===AGENTLAB_RESULT_END==="


class InputValidationError(TypeError):
    """case_input keys do not intersect the graph's declared input schema.

    Raised *before* astream — a mismatch here means the graph would silently
    ignore the whole input (e.g. ``{"query": ...}`` on a graph that reads
    ``messages``) and return a useless greeting, burning an entire experiment.
    """


# ---------------------------------------------------------------------------
# Public entrypoint: called by __main__.py after argparse parses.
# ---------------------------------------------------------------------------
def run_graph(
    factory_spec: str,
    case_input: dict[str, Any],
    run_kind: str = "CLEAN",
    kwargs: dict[str, Any] | None = None,
    timeout_seconds: int = 300,
    run_id: str | None = None,
    thread_id: str | None = None,
    env_file: str | None = None,
    target_cwd: str | None = None,
    extra_path: list[str] | None = None,
    fault_plan: dict[str, Any] | None = None,
    tool_policy: list[str] | None = None,
) -> int:
    """Run one LangGraph graph instance and print the result blob to stdout.

    Args:
        factory_spec: ``"pkg.mod:fn_name"`` or ``"pkg.mod:fn_name"`` (module path +
            colon + callable name).  The callable signature must be
            ``(checkpointer=None, **kwargs) -> CompiledStateGraph``.
        case_input: The TestCase.input dict, merged into the initial graph state.
        run_kind: ``CLEAN`` / ``FAULTED`` / ``MITIGATED``.  Non-CLEAN kinds
            require ``fault_plan`` and activate external fault injection by
            patching LangChain's BaseChatModel / BaseTool inside this process.
        kwargs: Additional keyword args forwarded to the factory.
        timeout_seconds: Hard timeout on graph.astream.
        run_id: Optional run identifier carried through to configurable.thread_id.
        thread_id: Explicit thread id; falls back to run_id or a new uuid.
        env_file: Optional path to a ``.env`` file; variables therein are
            loaded via ``dotenv.dotenv_values`` (imported lazily so that
            python-dotenv is *not* a hard requirement — if it is missing the
            file is silently skipped).
        target_cwd: If given, chdir into this before loading the factory.
        extra_path: Directories to prepend to ``sys.path`` before import —
            used by AgentLab worker to inject the target project root and
            (optionally) the AgentLab packages/runner root itself.
        fault_plan: Serialized FaultPlan (``{"version": ..., "faults": [...]}``)
            — required for FAULTED / MITIGATED runs.
        tool_policy: Optional tool-name allowlist enforced by... (reserved;
            not yet wired through the external patches — v1 scope note).

    Returns:
        0 on success, 1 on any failure (exception message goes through the
        JSON blob on stdout, never as a bare traceback).
    """
    # --- Step 0: prep env + path -------------------------------------------
    _load_env(env_file)
    for p in extra_path or []:
        if p and p not in sys.path:
            sys.path.insert(0, p)
    if target_cwd:
        os.chdir(target_cwd)

    result: dict[str, Any] = {
        "run_id": run_id or _uuid(),
        "run_kind": run_kind,
        "factory": factory_spec,
        "success": False,
    }

    # --- Step 0b: fault-plan validation (fail fast, before any work) --------
    fault_events: list[dict[str, Any]] = []
    uninstall_patches: Any = None
    runtime: FaultRuntime | None = None
    if run_kind != "CLEAN":
        try:
            faults = parse_fault_plan(fault_plan)
        except ValueError as exc:
            result.update({
                "success": False,
                "error_type": "FaultPlanError",
                "error_message": str(exc),
                "traceback": traceback.format_exc(),
            })
            _emit_blob(result)
            return 1
        if not faults:
            result.update({
                "success": False,
                "error_type": "FaultPlanError",
                "error_message": (
                    f"run_kind={run_kind} requires a non-empty fault plan"
                ),
            })
            _emit_blob(result)
            return 1
        runtime = FaultRuntime(faults, run_kind, thread_id=thread_id or run_id)

    try:
        # --- Step 1: resolve factory --------------------------------------
        factory = _resolve_factory(factory_spec)

        # --- Step 2: compile graph ----------------------------------------
        # langgraph is imported lazily inside this function so that the
        # runner module itself stays importable even when langgraph is not
        # available (e.g. when running unit tests for the runner module on
        # its own).
        import inspect

        from langgraph.checkpoint.memory import MemorySaver

        # 2a. 用 inspect 看工厂签名，有 checkpointer 参数就传进去（demo_agent 这种）；
        #     没有就只传用户给的 kwargs（随食出发._build_graph() 这种零参数工厂）。
        sig = inspect.signature(factory)
        factory_kwargs: dict[str, Any] = dict(kwargs or {})
        if "checkpointer" in sig.parameters:
            factory_kwargs["checkpointer"] = MemorySaver()

        factory_result = factory(**factory_kwargs)

        # 2b. 判断工厂返回的是已编译图（CompiledStateGraph —— 有 astream）
        #     还是未编译图（StateGraph —— 有 compile 但没 astream）。两种都支持。
        if hasattr(factory_result, "astream"):
            compiled = factory_result
        elif hasattr(factory_result, "compile"):
            compiled = factory_result.compile(checkpointer=MemorySaver())
        else:
            raise TypeError(
                f"factory {factory_spec} returned "
                f"{type(factory_result).__name__}, need StateGraph (has .compile) "
                f"or CompiledStateGraph (has .astream)"
            )

        # --- Step 2c: fail-fast input validation ---------------------------
        # Probe the graph's declared input schema; if none of the case_input
        # keys appear in it, the graph would silently ignore the input and
        # produce a useless run — fail now with the schema keys listed.
        _validate_case_input(compiled, case_input, factory_spec)

        # --- Step 3: run --------------------------------------------------
        if runtime is not None:
            # External fault injection: patch LangChain entrypoints in THIS
            # process only; restore right after astream completes.
            uninstall_patches = install_fault_patches(runtime, fault_events)
        try:
            final_state, trajectory_events = asyncio.run(
                _run_once(
                    compiled,
                    case_input,
                    run_kind=run_kind,
                    thread_id=thread_id or run_id or _uuid(),
                    timeout_seconds=timeout_seconds,
                )
            )
        finally:
            if uninstall_patches is not None:
                uninstall_patches()

        # --- Step 4: assemble result blob --------------------------------
        events = [*fault_events, *trajectory_events]
        result.update(
            {
                "success": True,
                "final_state": _jsonable(final_state),
                "events": [_jsonable(e) for e in events],
            }
        )
        result["trajectory_summary"] = _build_trajectory_summary(
            final_state, events, run_kind
        )

    except Exception as exc:  # noqa: BLE001 — we *want* every error captured
        result.update(
            {
                "success": False,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
                "traceback": traceback.format_exc(),
            }
        )
        result["trajectory_summary"] = {
            "final_state": {},
            "events": [_jsonable(e) for e in fault_events],
            "run_kind": run_kind,
            "fault_injection": summarize_faults(run_kind, fault_events, run_success=False),
        }

    _emit_blob(result)
    return 0 if result["success"] else 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _input_schema_keys(compiled: Any) -> list[str] | None:
    """Best-effort probe of the compiled graph's declared input keys."""
    try:
        schema = compiled.get_input_schema()
    except Exception:  # noqa: BLE001 — schema introspection is best-effort
        return None
    fields = getattr(schema, "model_fields", None) or getattr(schema, "__fields__", None)
    if fields:
        keys = list(fields.keys())
        # Newer langgraph versions wrap dict-style inputs in a pydantic
        # RootModel whose only field is "root" — the real keys are dynamic
        # and cannot be enumerated statically; skip validation (conservative,
        # no false positives) instead of rejecting every input.
        if keys == ["root"]:
            return None
        return keys
    annotations = getattr(schema, "__annotations__", None)
    return list(annotations.keys()) or None


def _validate_case_input(
    compiled: Any, case_input: dict[str, Any], factory_spec: str
) -> None:
    """Fail fast when the graph cannot possibly see any of the input keys."""
    if not isinstance(case_input, dict) or not case_input:
        return
    keys = _input_schema_keys(compiled)
    if not keys:
        return
    if not (set(case_input) & set(keys)):
        raise InputValidationError(
            f"case_input 的键与图 {factory_spec} 的 input schema 完全不交集 —— "
            f"图将静默忽略全部输入并返回无意义结果。\n"
            f"  case_input keys: {sorted(case_input)}\n"
            f"  graph input schema keys: {sorted(keys)}\n"
            f"  常见原因：图从 messages / user_prompt 读取用户输入，"
            f"却传了 {{\"query\": ...}} 等自定义键。"
        )


def _resolve_factory(spec: str) -> Any:
    """Parse ``"pkg.mod:fn"`` into a callable."""
    if ":" not in spec:
        raise ValueError(
            f"factory spec must look like 'pkg.mod:callable', got {spec!r}"
        )
    module_path, _, fn_name = spec.partition(":")
    module = importlib.import_module(module_path)
    fn = getattr(module, fn_name, None)
    if fn is None or not callable(fn):
        raise AttributeError(
            f"{module_path!r} has no callable {fn_name!r}"
        )
    return fn


async def _run_once(
    compiled_graph: Any,
    case_input: dict[str, Any],
    run_kind: str,
    thread_id: str,
    timeout_seconds: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run the compiled graph once and return (final_state, events)."""
    from langgraph.errors import GraphInterrupt

    # Initial state — inject the two fields AgentLab expects on every run.
    inputs: dict[str, Any] = dict(case_input)
    inputs.setdefault("trace", [])
    inputs.setdefault("call_count", 0)

    configurable: dict[str, Any] = {
        "thread_id": thread_id,
        "run_kind": run_kind,
        # fault_hook / policy / recording / recovery would go here once we
        # support FAULTED and MITIGATED run kinds — for CLEAN they are
        # simply absent (target agent reads them with `.get()`).
    }
    config: dict[str, Any] = {"configurable": configurable}

    final_state: dict[str, Any] = {}
    events: list[dict[str, Any]] = []

    try:
        async with asyncio.timeout(timeout_seconds):
            async for chunk in compiled_graph.astream(
                inputs, config=config, stream_mode="values"
            ):
                final_state = chunk  # "values" mode yields the full state each step
    except TimeoutError:
        raise RuntimeError(
            f"graph.astream timed out after {timeout_seconds}s"
        ) from None
    except GraphInterrupt as gi:  # pragma: no cover — depends on graph wiring
        # LangGraph pauses send GraphInterrupt; treat as soft failure so we
        # still capture whatever state we have so far.
        events.append(
            {
                "event_type": "graph_interrupt",
                "detail": _jsonable(str(gi)),
            }
        )

    return final_state, events


def _build_trajectory_summary(
    final_state: dict[str, Any],
    events: list[dict[str, Any]],
    run_kind: str,
) -> dict[str, Any]:
    """Reconstruct a minimal trajectory_summary shape that AgentLab expects."""
    return {
        "final_state": final_state,
        "events": events,
        "run_kind": run_kind,
        "fault_injection": summarize_faults(run_kind, events, run_success=True),
    }


def _emit_blob(result: dict[str, Any]) -> None:
    """Print the result blob with marker lines so AgentLab can parse it."""
    payload = json.dumps(result, ensure_ascii=False, default=_jsonable)
    sys.stdout.write("\n")
    sys.stdout.write(_BEGIN + "\n")
    sys.stdout.write(payload + "\n")
    sys.stdout.write(_END + "\n")
    sys.stdout.flush()


def _load_env(env_file: str | None) -> None:
    if not env_file:
        return
    path = Path(env_file)
    if not path.exists():
        return
    try:
        from dotenv import dotenv_values
    except ImportError:
        return  # python-dotenv 没装就跳过——不是硬依赖
    for key, value in dotenv_values(str(path)).items():
        if value is not None and key not in os.environ:
            os.environ[key] = value


# ---------------------------------------------------------------------------
# jsonable: make any state / chunk / event safe to json.dumps.
# ---------------------------------------------------------------------------

def _jsonable(obj: Any) -> Any:
    """Recursively convert arbitrary objects into JSON-serializable primitives.

    LangChain ``BaseMessage``, dataclasses, Pydantic models, and arbitrary
    ``__dict__`` objects all land up in LangGraph stream chunks — we flatten
    them here so the stdout blob is guaranteed to be valid JSON.
    """
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, (list, tuple)):
        return [_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}

    # Pydantic v2 (.model_dump) / v1 (.dict)
    if hasattr(obj, "model_dump"):
        try:
            return _jsonable(obj.model_dump(mode="json"))
        except Exception:  # noqa: BLE001
            pass
    if hasattr(obj, "dict") and not isinstance(obj, type):
        try:
            return _jsonable(obj.dict())
        except Exception:  # noqa: BLE001
            pass

    # dataclass
    if hasattr(obj, "__dataclass_fields__"):
        try:
            from dataclasses import asdict
            return _jsonable(asdict(obj))
        except Exception:  # noqa: BLE001
            pass

    # LangChain message-like objects often have .content / .type
    content = getattr(obj, "content", None)
    if content is not None:
        kind = getattr(obj, "type", None) or getattr(obj, "role", None) or type(obj).__name__
        return {"type": kind, "content": _jsonable(content)}

    # Last resort: __dict__ or repr
    if hasattr(obj, "__dict__"):
        return _jsonable(obj.__dict__)
    return repr(obj)


def _uuid() -> str:
    import uuid

    return uuid.uuid4().hex


__all__ = ["run_graph", "InputValidationError"]
