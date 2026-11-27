"""CLI entrypoint: ``python -m agentlab_runner ...``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import run_graph


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agentlab_runner",
        description=(
            "Run a LangGraph graph inside the target project's own venv "
            "and emit a single JSON result blob on stdout."
        ),
    )
    p.add_argument(
        "--factory",
        required=True,
        help="Factory callable spec, e.g. 'pkg.mod:build_graph'.",
    )
    p.add_argument(
        "--case-input",
        required=True,
        help="JSON string — the TestCase.input dict.",
    )
    p.add_argument(
        "--run-kind",
        default="CLEAN",
        choices=["CLEAN", "FAULTED", "MITIGATED"],
        help="CLEAN = plain run; FAULTED = inject faults; MITIGATED = inject + retry recovery.",
    )
    p.add_argument(
        "--fault-plan",
        default=None,
        help="JSON string — serialized FaultPlan {version, faults:[...]} (required for FAULTED/MITIGATED).",
    )
    p.add_argument(
        "--tool-policy",
        default=None,
        help="JSON string — list of allowed tool names (reserved; not enforced yet).",
    )
    p.add_argument(
        "--kwargs",
        default="{}",
        help="JSON string — forwarded to the factory as **kwargs.",
    )
    p.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="Hard timeout on graph.astream in seconds.",
    )
    p.add_argument("--run-id", default=None, help="Run identifier.")
    p.add_argument("--thread-id", default=None, help="Explicit LangGraph thread id.")
    p.add_argument("--env-file", default=None, help="Optional path to a .env file.")
    p.add_argument(
        "--cwd",
        default=None,
        dest="target_cwd",
        help="Chdir into this directory before importing the factory.",
    )
    p.add_argument(
        "--extra-path",
        action="append",
        default=None,
        help="Additional directory to prepend to sys.path. Repeatable.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    try:
        case_input = json.loads(args.case_input)
    except json.JSONDecodeError as exc:
        print(
            f"agentlab_runner: --case-input is not valid JSON: {exc}",
            file=sys.stderr,
        )
        return 2
    try:
        kwargs = json.loads(args.kwargs)
    except json.JSONDecodeError as exc:
        print(
            f"agentlab_runner: --kwargs is not valid JSON: {exc}",
            file=sys.stderr,
        )
        return 2

    fault_plan = None
    if args.fault_plan:
        try:
            fault_plan = json.loads(args.fault_plan)
        except json.JSONDecodeError as exc:
            print(
                f"agentlab_runner: --fault-plan is not valid JSON: {exc}",
                file=sys.stderr,
            )
            return 2

    tool_policy = None
    if args.tool_policy:
        try:
            tool_policy = json.loads(args.tool_policy)
        except json.JSONDecodeError as exc:
            print(
                f"agentlab_runner: --tool-policy is not valid JSON: {exc}",
                file=sys.stderr,
            )
            return 2

    # If --cwd is relative, resolve it now so os.chdir inside run_graph sees an
    # absolute path (LangGraph internals sometimes re-resolve relative paths).
    target_cwd = args.target_cwd
    if target_cwd:
        target_cwd = str(Path(target_cwd).resolve())

    return run_graph(
        factory_spec=args.factory,
        case_input=case_input,
        run_kind=args.run_kind,
        kwargs=kwargs,
        timeout_seconds=args.timeout,
        run_id=args.run_id,
        thread_id=args.thread_id,
        env_file=args.env_file,
        target_cwd=target_cwd,
        extra_path=args.extra_path,
        fault_plan=fault_plan,
        tool_policy=tool_policy,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
