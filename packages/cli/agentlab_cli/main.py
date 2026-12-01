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
from pathlib import Path
from typing import Any, Optional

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
    console.print("agentlab v0.1.0 (phase 2 differentiation)")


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
# baseline / regress groups (Phase 2)
# ---------------------------------------------------------------------------


baseline_app = typer.Typer(help="Capture and list metric baselines.")
app.add_typer(baseline_app, name="baseline")


@baseline_app.command("capture")
def baseline_capture(experiment_id: str = typer.Argument(..., help="Experiment ID")) -> None:
    """Snapshot an experiment's metrics as a reusable baseline."""
    from agentlab.scoring.reporting import capture_baseline

    async def _go(repos, sess):
        baseline = await capture_baseline(repos, experiment_id)
        await sess.commit()
        return baseline

    try:
        baseline = _run_async(_db_ctx(_go))
    except ValueError as e:
        console.print(f"[red]✗ {e}[/red]")
        raise typer.Exit(1) from e

    console.print(f"[green]✓ baseline {baseline.id}[/green]")
    console.print(f"  pass_rate={baseline.pass_rate:.4f} "
                  f"recovery={baseline.fault_recovery_rate:.4f} "
                  f"flaky={baseline.flaky_rate:.4f}")


@baseline_app.command("list")
def baseline_list() -> None:
    """List captured baselines."""
    async def _go(repos, sess):
        return await repos.baselines.list(limit=100)

    items = _run_async(_db_ctx(_go))
    if not items:
        console.print("[dim]no baselines captured[/dim]")
        return
    table = Table(title="Baselines")
    table.add_column("id", style="cyan")
    table.add_column("agent_version")
    table.add_column("pass_rate", justify="right")
    table.add_column("recovery", justify="right")
    table.add_column("flaky", justify="right")
    for b in items:
        table.add_row(
            b.id[:12] + "...", b.agent_version_id[:12] + "...",
            f"{b.pass_rate:.3f}", f"{b.fault_recovery_rate:.3f}", f"{b.flaky_rate:.3f}",
        )
    console.print(table)


regress_app = typer.Typer(help="Compare a candidate experiment against a baseline.")
app.add_typer(regress_app, name="regress")


@regress_app.command("compare")
def regress_compare(
    baseline_id: str = typer.Argument(..., help="Baseline ID"),
    candidate_experiment_id: str = typer.Argument(..., help="Candidate experiment ID"),
) -> None:
    """Generate a regression report; exit code 1 when the quality gate fails."""
    from agentlab.scoring.reporting import build_regression_report

    async def _go(repos, sess):
        report = await build_regression_report(
            repos,
            baseline_id=baseline_id,
            candidate_experiment_id=candidate_experiment_id,
        )
        await sess.commit()
        return report

    try:
        report = _run_async(_db_ctx(_go))
    except ValueError as e:
        console.print(f"[red]✗ {e}[/red]")
        raise typer.Exit(1) from e

    overall = (
        report.overall_status.value
        if hasattr(report.overall_status, "value")
        else report.overall_status
    )
    gate = "[green]PASS[/green]" if report.gate_passed else "[red]FAIL[/red]"
    console.print(f"[bold]Regression report {report.id}[/bold]  status={overall}  gate={gate}")
    for failure in report.gate_failures:
        console.print(f"  [red]- {failure}[/red]")
    for case in report.per_case:
        style = {
            "regressed": "red", "improved": "green", "new_failure": "red",
        }.get(case.get("regression_status"), "dim")
        console.print(
            f"  [{style}]{case.get('regression_status')}[/{style}] "
            f"{case.get('case_id')[:12]}... "
            f"({case.get('baseline_status')} → {case.get('candidate_status')})"
        )

    if not report.gate_passed:
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# run group — checkpoint fork
# ---------------------------------------------------------------------------


run_app = typer.Typer(help="Inspect runs and fork from checkpoints.")
app.add_typer(run_app, name="run")


@run_app.command("fork")
def run_fork(
    source_run_id: str = typer.Argument(..., help="Source run ID"),
    checkpoint: str = typer.Option(
        "", "--checkpoint", "-c", help="Checkpoint ID (default: run's latest)"
    ),
    patch: str = typer.Option("{}", "--patch", "-p", help="JSON state patch"),
    thread: str = typer.Option("", "--thread", help="Explicit fork thread ID"),
) -> None:
    """Fork a new run off a checkpoint (original thread untouched)."""
    import json as _json

    try:
        state_patch = _json.loads(patch or "{}")
    except _json.JSONDecodeError as e:
        console.print(f"[red]✗ invalid --patch JSON: {e}[/red]")
        raise typer.Exit(1) from e

    from apps.worker.agentlab_worker.tasks.experiment import _execute_fork_run_async

    try:
        result = _run_async(_execute_fork_run_async(
            source_run_id=source_run_id,
            checkpoint_id=checkpoint or None,
            state_patch=state_patch,
            fork_thread_id=thread or None,
        ))
    except ValueError as e:
        console.print(f"[red]✗ {e}[/red]")
        raise typer.Exit(1) from e

    console.print(f"[green]✓ forked run {result['run_id']}[/green]")
    console.print(f"  source:     {result['source_run_id']}")
    console.print(f"  thread:     {result['thread_id']}")
    console.print(f"  checkpoint: {result['checkpoint_id']}")
    console.print(f"  scores:     {[s['metric'] for s in result['score']['scores']]}")


# ---------------------------------------------------------------------------
# standalone group — single-machine mode (no DB / broker required)
# ---------------------------------------------------------------------------


std_app = typer.Typer(help="单机模式：无需数据库/消息队列，直接测一个目标 agent。")
app.add_typer(std_app, name="local", help="Standalone single-machine mode.")


@std_app.command("run")
def local_run(
    config: str = typer.Argument(..., help="实验矩阵配置文件路径（.json / .yaml）"),
    results_dir: str = typer.Option("", "--results-dir", "-o", help="结果输出目录（默认: 配置文件同级 results/）"),
    fresh: bool = typer.Option(False, "--fresh", help="忽略已有结果，从头重跑"),
    no_judge: bool = typer.Option(False, "--no-judge", help="跳过 LLM Judge 评分"),
) -> None:
    """Run a full experiment matrix against a target agent's venv, then write an HTML report."""
    from agentlab_cli.standalone import aggregate, execute_matrix, load_config, load_env_file
    from agentlab.scoring.llm_judge import LLMJudge
    from agentlab_cli.report_html import write_report

    try:
        matrix = load_config(config)
    except Exception as e:  # noqa: BLE001
        console.print(f"[red]✗ 配置加载失败: {e}[/red]")
        raise typer.Exit(1)

    cfg_path = Path(config).resolve()
    # Per-config results dir so two configs in the same folder never collide.
    rd = Path(results_dir) if results_dir else cfg_path.parent / "results" / cfg_path.stem

    judge = None
    if not no_judge:
        env = load_env_file(matrix.get("target", {}).get("env_file") or matrix.get("env_file"))
        judge = LLMJudge.from_env(env, model=(matrix.get("judge") or {}).get("model", "qwen-flash"))
        if judge is None:
            console.print("[yellow]! 未找到 DASHSCOPE_API_KEY/OPENAI_API_KEY，跳过 LLM Judge[/yellow]")

    console.print(f"[bold]AgentLab 单机实验[/bold]  target={matrix['target'].get('name')}  "
                  f"factory={matrix['target'].get('factory')}")
    try:
        summary = execute_matrix(matrix, results_dir=rd, fresh=fresh, judge=judge,
                                 log=lambda m: console.print(m))
    except SystemExit:
        raise typer.Exit(2)

    (rd / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    records = _load_records(rd / "matrix_runs.jsonl")
    report_path = write_report(matrix, records, summary, rd / "report.html")

    console.print(f"\n[green]✓ 完成[/green]  结果目录: {rd}")
    _print_summary_table(summary)
    console.print(f"[bold]报告:[/bold] {report_path}")


@std_app.command("report")
def local_report(
    config: str = typer.Argument(..., help="实验矩阵配置文件路径"),
    results_dir: str = typer.Option("", "--results-dir", "-o", help="结果目录（默认: 配置文件同级 results/）"),
    recalc_assertions: bool = typer.Option(False, "--recalc-assertions", help="按当前配置重算确定性断言（不重跑 LLM）"),
) -> None:
    """Rebuild the HTML report from existing results (no runs executed)."""
    from agentlab_cli.standalone import (
        aggregate, load_config, load_records_consolidated, recalc_assertions as _recalc,
    )
    from agentlab_cli.report_html import write_report

    matrix = load_config(config)
    cfg_path = Path(config).resolve()
    rd = Path(results_dir) if results_dir else cfg_path.parent / "results" / cfg_path.stem
    jsonl = rd / "matrix_runs.jsonl"
    if not jsonl.exists():
        console.print("[red]✗ 没有找到结果文件，先执行 local run[/red]")
        raise typer.Exit(1)
    consolidated = load_records_consolidated(jsonl)
    if recalc_assertions:
        changed = _recalc(matrix, consolidated)
        console.print(f"[cyan]↻ 断言已按当前配置重算（{changed} 条记录变更）[/cyan]")
        # Persist refreshed assertions back to JSONL so subsequent reports agree.
        with jsonl.open("w", encoding="utf-8") as f:
            for rec in consolidated:
                f.write(json.dumps({"phase": "run", **rec.to_dict()}, ensure_ascii=False) + "\n")
    records = [r.to_dict() for r in consolidated]
    summary = aggregate(matrix, consolidated)
    (rd / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = write_report(matrix, records, summary, rd / "report.html")
    _print_summary_table(summary)
    console.print(f"[bold]报告:[/bold] {report_path}")


@std_app.command("init")
def local_init(
    target: str = typer.Argument(..., help="目标 agent 项目根目录"),
    out: str = typer.Option("", "--out", help="输出配置文件路径（默认: 当前目录 agentlab_matrix_<项目名>.json）"),
) -> None:
    """Scan a target agent project and generate a starter experiment config."""
    from agentlab_cli.standalone import init_target

    try:
        out_path = init_target(target, out or None)
    except ValueError as e:
        console.print(f"[red]✗ {e}[/red]")
        raise typer.Exit(1)

    import json as _json
    cfg = _json.loads(Path(out_path).read_text(encoding="utf-8"))
    console.print(f"[green]✓ 生成配置 {out_path}[/green]")
    console.print(f"  factory:     {cfg['target']['factory']}")
    console.print(f"  venv_python: {cfg['target']['venv_python']}")
    console.print(f"  env_file:    {cfg['target']['env_file'] or '(未找到 .env)'}")
    console.print("[dim]下一步：把 cases 换成真实评测问题，然后 agentlab local run <配置>[/dim]")


def _load_records(jsonl: Path) -> list[dict[str, Any]]:
    out = []
    for line in jsonl.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            if d.get("phase") == "run":
                out.append(d)
    return out


def _print_summary_table(summary: dict[str, Any]) -> None:
    table = Table(title="可靠性指标汇总")
    table.add_column("指标")
    table.add_column("值", justify="right")
    lat = summary.get("recovery_latency_overhead_ms") or {}
    gap = summary.get("degradation_quality_gap") or {}
    rows = [
        ("注入命中率", summary.get("injection_hit_rate")),
        ("CLEAN 基线成功率", summary.get("clean_success_rate")),
        ("FAULTED 传播率", summary.get("faulted_propagation_rate")),
        ("FAULTED 优雅降级率", summary.get("faulted_graceful_rate")),
        ("MITIGATED 恢复率(硬故障)", summary.get("mitigated_recovery_rate_hard", summary.get("mitigated_recovery_rate"))),
        ("恢复延迟开销 mean/max ms", f"{lat.get('mean')}/{lat.get('max')} (n={lat.get('n')})"),
        ("降级质量差 mean", f"{gap.get('mean')} (n={gap.get('n')})"),
        ("断言通过", (f"{(summary.get('assertions') or {}).get('passed')}/{(summary.get('assertions') or {}).get('total')}"
                     if (summary.get("assertions") or {}).get("total") else "未配置")),
    ]
    for k, v in rows:
        table.add_row(k, "–" if v is None else str(v))
    console.print(table)


# ---------------------------------------------------------------------------
# entry-point
# ---------------------------------------------------------------------------


def main() -> None:
    app()


if __name__ == "__main__":
    main()
