"""Client-side helper: spawn ``-m agentlab_runner`` in a target venv.

This module lives next to the runner it drives.  It is deliberately
framework-free (no pydantic / sqlalchemy / celery) so that *any* AgentLab
surface — the Celery worker executor, the standalone CLI, ad-hoc scripts —
can drive a target agent's venv through the same stdout-blob protocol.

Protocol recap (see ``agentlab_runner`` docstring): the child prints a JSON
blob between ``===AGENTLAB_RESULT_BEGIN===`` / ``===AGENTLAB_RESULT_END===``
markers on stdout; everything else on stdout/stderr is diagnostics.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_BEGIN = "===AGENTLAB_RESULT_BEGIN==="
_END = "===AGENTLAB_RESULT_END==="


class RunnerSpawnError(RuntimeError):
    """The spawned runner failed (non-zero rc, error blob, or no blob).

    Attributes:
        error_type: ``blob["error_type"]`` when available (e.g.
            ``InputValidationError`` — callers use this to abort a whole
            matrix instead of burning the remaining runs on a config bug).
    """

    def __init__(self, message: str, error_type: str = "", blob: dict[str, Any] | None = None):
        super().__init__(message)
        self.error_type = error_type
        self.blob = blob or {}


@dataclass
class RuntimeSpec:
    """How to reach the target agent's own environment."""

    venv_python: str
    cwd: str = ""
    env_file: str = ""
    timeout: int = 300
    extra_env: dict[str, str] = field(default_factory=dict)


def parse_runner_blob(stdout: str) -> dict[str, Any]:
    """Extract the JSON blob between the marker lines in runner stdout."""
    if not stdout:
        return {"success": False, "error_message": "(runner produced no stdout)"}

    # Take the *last* pair — the graph itself may print debug output first.
    begin_idx = stdout.rfind(_BEGIN)
    end_idx = stdout.rfind(_END)
    if begin_idx == -1 or end_idx == -1 or end_idx <= begin_idx:
        return {
            "success": False,
            "error_message": "(runner stdout missing AGENTLAB_RESULT markers)",
            "stdout_tail": stdout[-2000:],
        }
    json_text = stdout[begin_idx + len(_BEGIN) : end_idx].strip()
    try:
        return json.loads(json_text)
    except json.JSONDecodeError as exc:
        return {
            "success": False,
            "error_message": f"(runner blob is not valid JSON: {exc})",
            "blob_tail": json_text[-1000:],
        }


def runner_root() -> str:
    """Absolute path of the ``agentlab_runner`` package root (for PYTHONPATH)."""
    return Path(__file__).resolve().parent.parent.as_posix()


def run_in_target_venv(
    *,
    runtime: RuntimeSpec,
    factory_path: str,
    case_input: dict[str, Any],
    run_kind: str = "CLEAN",
    run_id: str = "",
    kwargs: dict[str, Any] | None = None,
    fault_plan: dict[str, Any] | None = None,
    thread_id: str | None = None,
) -> dict[str, Any]:
    """Spawn the runner in the target venv and return its result blob.

    Returns the full blob (``run_id`` / ``success`` / ``final_state`` /
    ``events`` / ``trajectory_summary`` / ``error_type`` ...).

    Raises:
        RunnerSpawnError: subprocess launch failure, timeout, non-zero rc,
            or the blob reports ``success=False``.  ``error_type`` carries
            the runner's classification (e.g. ``InputValidationError``).
    """
    if not Path(runtime.venv_python).exists():
        raise RunnerSpawnError(f"runtime.venv_python does not exist: {runtime.venv_python}")

    # PYTHONPATH: agentlab_runner itself + the target project root.
    extra_paths = [runner_root()]
    if runtime.cwd:
        extra_paths.append(runtime.cwd)

    cmd: list[str] = [
        runtime.venv_python,
        "-m",
        "agentlab_runner",
        "--factory",
        factory_path,
        "--case-input",
        json.dumps(case_input, ensure_ascii=False),
        "--run-kind",
        run_kind.upper(),
        "--kwargs",
        json.dumps(kwargs or {}, ensure_ascii=False),
        "--run-id",
        run_id or "cli-" + os.urandom(4).hex(),
        "--thread-id",
        thread_id or run_id or "cli",
        "--timeout",
        str(runtime.timeout),
        "--cwd",
        runtime.cwd or runner_root(),
    ]
    if runtime.env_file:
        cmd += ["--env-file", runtime.env_file]
    if fault_plan is not None:
        cmd += ["--fault-plan", json.dumps(fault_plan, ensure_ascii=False, default=str)]
    for ep in extra_paths:
        cmd += ["--extra-path", ep]

    sp_env = os.environ.copy()
    existing_pp = sp_env.get("PYTHONPATH", "")
    pp_parts = extra_paths + ([existing_pp] if existing_pp else [])
    sp_env["PYTHONPATH"] = os.pathsep.join(pp_parts)
    sp_env.update(runtime.extra_env)

    try:
        proc = subprocess.run(
            cmd,
            env=sp_env,
            capture_output=True,
            text=True,
            cwd=runtime.cwd or None,
            timeout=runtime.timeout + 60,  # grace on top of the graph timeout
        )
    except subprocess.TimeoutExpired as exc:
        raise RunnerSpawnError(
            f"runner timed out at {runtime.timeout + 60}s for {factory_path}"
        ) from exc
    except OSError as exc:
        raise RunnerSpawnError(f"could not launch {runtime.venv_python}: {exc}") from exc

    blob = parse_runner_blob(proc.stdout)
    if proc.returncode != 0 or not blob.get("success"):
        err_type = str(blob.get("error_type", ""))
        err_msg = str(blob.get("error_message", ""))
        err_tb = str(blob.get("traceback", ""))
        stderr_tail = proc.stderr.strip()[-2000:] if proc.stderr else ""
        ctx = err_msg or "(no error message)"
        detail = f"{err_type}: {ctx}" if err_type else ctx
        if err_tb:
            detail += f"\n--- runner traceback ---\n{err_tb}"
        if stderr_tail and not err_tb:
            detail += f"\n--- subprocess stderr ---\n{stderr_tail}"
        raise RunnerSpawnError(detail, error_type=err_type, blob=blob)

    return blob


__all__ = ["RuntimeSpec", "RunnerSpawnError", "parse_runner_blob", "run_in_target_venv", "runner_root"]
