"""AgentLab CLI entry-point.

Usage examples::

    agentlab --help
    agentlab experiment run --suite recipes-reliability --baseline agent-v1 --candidate agent-v2
    agentlab suite list
    agentlab run replay --run-id <id>

This is a thin Typer wrapper — real implementation comes in phase 2.
"""

from __future__ import annotations

import typer
from rich.console import Console

app = typer.Typer(help="AgentLab CLI — manage and run agent reliability experiments.")
console = Console()


@app.command()
def version() -> None:
    """Print AgentLab version."""
    console.print("agentlab v0.1.0")


@app.command("experiment")
def experiment_group() -> None:
    """Manage experiments (create, submit, run, cancel)."""
    # Phase 2: subcommands
    console.print("[yellow]experiment subcommands not yet implemented — phase 2.[/]")


@app.command("suite")
def suite_group() -> None:
    """Manage test suites and cases."""
    console.print("[yellow]suite subcommands not yet implemented — phase 2.[/]")


@app.command("run")
def run_group() -> None:
    """Run-level operations (replay, fork, inspect)."""
    console.print("[yellow]run subcommands not yet implemented — phase 2.[/]")


@app.command("report")
def report_group() -> None:
    """Generate and inspect reports and regression comparisons."""
    console.print("[yellow]report subcommands not yet implemented — phase 2.[/]")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
