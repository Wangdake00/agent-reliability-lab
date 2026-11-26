"""CLI core logic direct test (bypasses Typer arg parsing)."""
import asyncio
from apps.api.app.db.session import get_session_factory
from agentlab.db.repositories import Repositories
from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async


async def run() -> None:
    factory = get_session_factory()
    async with factory() as sess:
        repos = Repositories(sess)
        suites = await repos.suites.list(limit=5)
        versions = await repos.versions.list(limit=5)
        plans = await repos.fault_plans.list(limit=5)
        if not suites or not versions:
            print("no fixtures in DB — create some first")
            return
        suite = suites[0]
        ver = versions[0]
        plan = plans[0] if plans else None
        agent = await repos.agents.get(ver.agent_id)
        exp = await repos.experiments.create(
            name="cli-direct-" + suite.name[:6],
            agent_id=agent.id,
            agent_version_id=ver.id,
            suite_id=suite.id,
            fault_plan_id=plan.id if plan else None,
            repeat_count=1,
        )
        await sess.commit()
        print(f"Created experiment {exp.id}")

    outcome = await _execute_experiment_async(exp.id)
    print(f"Status: {outcome['status']}  runs: {outcome['total_runs']}  errors: {outcome['errors']}")
    for r in outcome["results"]:
        print(f"  {r['run_kind']:10s} status={r['status']}  checkpoints={r['checkpoints']}")


if __name__ == "__main__":
    asyncio.run(run())
