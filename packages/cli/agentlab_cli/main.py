"""AgentLab CLI — Phase 1 minimal commands.

Run an end-to-end experiment without the API server or Celery broker.
Everything flows directly through the Repository + worker async core.

    agentlab experiment run <suite_id> <baseline_id> <candidate_id> --fault-plan <plan_id> --repeat 2
"""

# --- Patch Typer/Click make_metavar for cross-version compatibility ---
import click
import typer.core as _tc

_orig_pm = click.Parameter.make_metavar
def _patched_pm(self, ctx=None):
    try:
        return _orig_pm(self, ctx) if ctx is not None else self.name.upper()
    except TypeError:
        return self.name.upper()
click.Parameter.make_metavar = _patched_pm

for _cls_name in ("TyperArgument", "TyperOption"):
    if hasattr(_tc, _cls_name):
        _cls = getattr(_tc, _cls_name)
        if hasattr(_cls, "make_metavar"):
            _orig_cls_mm = _cls.make_metavar
            def _patched_cls_mm(self, ctx=None):
                try:
                    return _orig_cls_mm(self, ctx) if ctx is not None else self.name.upper()
                except TypeError:
                    return self.name.upper()
            _cls.make_metavar = _patched_cls_mm
# -----------------------------------------------------------------------

import asyncio
import json
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="AgentLab CLI — manage and run agent reliability experiments.")
console = Console()


def _run_async(coro):
    """Run an async coroutine from sync CLI context."""
    return asyncio.run(coro)


async def _db_ctx(fn):
    """Wrap a function that needs Repositories inside a fresh session."""
    from apps.api.app.db.session import get_session_factory
    from agentlab.db.repositories import Repositories

    factory = get_session_factory()
    async with factory() as sess:
        repos = Repositories(sess)
        return await fn(repos, sess)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@app.command()
def version() -> None:
    """Print AgentLab version."""
    console.print("agentlab v0.1.0 (phase 1 MVP)")


# ---------------------------------------------------------------------------
# experiment group
# ---------------------------------------------------------------------------


exp_app = typer.Typer(help="Manage and run experiments.")
app.add_typer(exp_app, name="experiment", help="Create + run experiments via CLI.")


@exp_app.command("run")
def experiment_run(
    suite: str = typer.Argument(..., help="Test suite ID"),
    baseline: str = typer.Argument(..., help="Baseline agent version ID"),
    candidate: str = typer.Argument(..., help="Candidate agent version ID"),
    fault_plan: str = typer.Option("", "--fault-plan", "-f", help="Fault plan ID (optional)"),
    repeat: int = typer.Option(1, "--repeat", "-n", help="Repeat count per run group"),
    output: str = typer.Option("table", "--output", "-o", help="Output format: table | json"),
    enable_mitigation: bool = typer.Option(False, "--enable-mitigation", help="Enable mitigation run group"),
) -> None:
    """Run a full experiment (CLEAN + optional FAULTED + optional MITIGATED)."""
    if output not in ("table", "json"):
        console.print(f"[red]unknown output format: {output}[/red]")
        raise typer.Exit(1)

    console.print("[bold]AgentLab — Experiment Runner[/bold]")
    console.print(f"  suite=[cyan]{suite}[/cyan]  baseline=[cyan]{baseline}[/cyan]  candidate=[cyan]{candidate}[/cyan]")
    if fault_plan:
        console.print(f"  fault-plan=[cyan]{fault_plan}[/cyan]")
    console.print(f"  repeat={repeat}  mitigation={enable_mitigation}\n")

    # --- Create experiment ---
    async def _create(repos, sess):
        version = await repos.versions.get(candidate)
        if version is None:
            raise RuntimeError(f"candidate version {candidate} not found")
        agent = await repos.agents.get(version.agent_id)
        if agent is None:
            raise RuntimeError(f"agent for version {candidate} not found")
        suite_obj = await repos.suites.get(suite)
        if suite_obj is None:
            raise RuntimeError(f"suite {suite} not found")
        plan_id = None
        if fault_plan:
            plan = await repos.fault_plans.get(fault_plan)
            if plan is None:
                raise RuntimeError(f"fault plan {fault_plan} not found")
            plan_id = fault_plan

        exp = await repos.experiments.create(
            name=f"cli-run-{suite[:8]}",
            agent_id=agent.id,
            agent_version_id=candidate,
            suite_id=suite,
            fault_plan_id=plan_id,
            repeat_count=repeat,
            enable_mitigation=enable_mitigation,
        )
        await sess.commit()
        return exp

    try:
        exp = _run_async(_db_ctx(_create))
    except RuntimeError as e:
        console.print(f"[red]✗ {e}[/red]")
        raise typer.Exit(1)

    console.print(f"[green]✓ created experiment {exp.id}[/green]")
    console.print("[dim]executing runs...[/dim]")

    # --- Execute ---
    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async
    outcome = _run_async(_execute_experiment_async(exp.id))

    console.print(f"[green]✓ finished  status={outcome['status']}[/green]")
    console.print(f"  total runs:  {outcome['total_runs']}")
    console.print(f"  errors:      {outcome['errors']}")

    if output == "json":
        report = {
            "experiment_id": exp.id,
            "outcome": outcome,
            "results": [
                {"run_kind": r["run_kind"], "checkpoints": r["checkpoints"]}
                for r in outcome["results"]
            ],
        }
        console.print(json.dumps(report, indent=2))
        return

    table = Table(title=f"Experiment runs — {exp.id[:12]}...")
    table.add_column("#", justify="right")
    table.add_column("run_kind")
    table.add_column("status")
    table.add_column("checkpoints", justify="right")

    for i, r in enumerate(outcome["results"], 1):
        status_mark = "[green]✓[/green]" if r["status"] == "completed" else f"[red]{r['status']}[/red]"
        table.add_row(str(i), r["run_kind"], status_mark, str(r["checkpoints"]))

    console.print(table)


# ---------------------------------------------------------------------------
# suite group
# ---------------------------------------------------------------------------


suite_app = typer.Typer(help="Manage test suites.")
app.add_typer(suite_app, name="suite")


@suite_app.command("list")
def suite_list() -> None:
    """List all test suites."""
    async def _list(repos, sess):
        return await repos.suites.list(limit=100)
    suites = _run_async(_db_ctx(_list))
    if not suites:
        console.print("[dim]no suites in database[/dim]")
        return
    table = Table(title="Test Suites")
    table.add_column("id", style="cyan")
    table.add_column("name")
    table.add_column("version")
    for s in suites:
        table.add_row(s.id[:12] + "...", s.name, s.version_tag)
    console.print(table)


# ---------------------------------------------------------------------------
# report group
# ---------------------------------------------------------------------------


report_app = typer.Typer(help="View experiment summaries.")
app.add_typer(report_app, name="report")


@report_app.command("summary")
def report_summary(experiment_id: str = typer.Argument(..., help="Experiment ID")) -> None:
    """Print a run-status + duration breakdown for an experiment."""
    async def _go(repos, sess):
        exp = await repos.experiments.get(experiment_id)
        if exp is None:
            raise RuntimeError(f"experiment {experiment_id} not found")
        runs = await repos.runs.list_by_experiment(experiment_id)
        breakdown = await repos.runs.aggregate_status(experiment_id)
        return exp, runs, breakdown

    try:
        exp, runs, breakdown = _run_async(_db_ctx(_go))
    except RuntimeError as e:
        console.print(f"[red]✗ {e}[/red]")
        raise typer.Exit(1)

    console.print(f"[bold]Experiment {exp.id}[/bold]  name={exp.name}  status=[cyan]{exp.status.value}[/cyan]")
    console.print(f"  total runs:  {len(runs)}")

    table = Table(title="Run Status Breakdown")
    table.add_column("status")
    table.add_column("count", justify="right")
    for status, count in breakdown.items():
        if count > 0:
            style = {"completed": "green", "failed": "red", "running": "yellow"}.get(status, "dim")
            table.add_row(f"[{style}]{status}[/{style}]", str(count))
    console.print(table)

    if runs:
        kind_durations: dict[str, list[int]] = {}
        for r in runs:
            k = r.run_kind.value if hasattr(r.run_kind, "value") else str(r.run_kind)
            kind_durations.setdefault(k, []).append(r.duration_ms or 0)

        table2 = Table(title="Duration by Run Kind (ms)")
        table2.add_column("run_kind")
        table2.add_column("min", justify="right")
        table2.add_column("avg", justify="right")
        table2.add_column("max", justify="right")
        for k, v in kind_durations.items():
            style = {"clean": "green", "faulted": "yellow", "mitigated": "blue"}.get(k, "")
            table2.add_row(f"[{style}]{k}[/{style}]", str(min(v)), str(sum(v)//len(v)), str(max(v)))
        console.print(table2)


# ---------------------------------------------------------------------------
# entry-point
# ---------------------------------------------------------------------------


def main() -> None:
    app()


if __name__ == "__main__":
    main()
