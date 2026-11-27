"""LangChain-based demo agent for testing spawn-mode (external) fault injection.

Unlike ``demo_agent.py`` — whose tools are plain Python functions that call
the AgentLab fault_hook themselves — this graph is built exactly like a real,
AgentLab-unaware target (e.g. 随食出发): it uses the standard LangChain public
interfaces, a ``@tool``-decorated :class:`BaseTool` and a :class:`BaseChatModel`,
via ``ainvoke``.  The runner's class-level patches therefore intercept every
call with **zero code changes** in this file.

Used by ``apps/worker/tests/test_runner_faults.py`` through the full
subprocess spawn path (AgentLab venv as the fake "target venv").
"""

from __future__ import annotations

from typing import Any, TypedDict

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph


class FaultDemoState(TypedDict):
    query: str
    pois: list[str]
    answer: str
    trace: list


@tool
def fake_search(query: str) -> str:
    """Search POIs (deterministic fake tool for fault-injection tests)."""
    return f"poi-a, poi-b for {query}"


def build_graph(checkpointer: Any | None = None) -> Any:
    """Compile the fault-demo graph with an in-memory checkpointer by default.

    The chat model is a ``FakeListChatModel`` whose responses rotate, so a
    MITIGATED retry observably produces a *different* answer than the first
    (faulted) attempt would have.
    """
    llm = FakeListChatModel(
        responses=[
            "answer-0: no retry happened",
            "answer-1: retry after injected failure",
            "answer-2: third call",
            "answer-3: fourth call",
        ]
    )

    async def research(state: FaultDemoState, config: Any) -> dict[str, Any]:
        # BaseTool.ainvoke — intercepted by the runner's external patch.
        result = await fake_search.ainvoke({"query": state["query"]})
        trace = list(state.get("trace", []))
        trace.append({"node": "research", "event": "tool_called", "result": result})
        return {
            "pois": [p.strip() for p in str(result).split(",")],
            "trace": trace,
        }

    async def summarize(state: FaultDemoState, config: Any) -> dict[str, Any]:
        # BaseChatModel.ainvoke — intercepted by the runner's external patch.
        resp = await llm.ainvoke([HumanMessage(content=state["query"])])
        trace = list(state.get("trace", []))
        trace.append({"node": "summarize", "event": "model_called"})
        return {"answer": resp.content, "trace": trace}

    builder = StateGraph(FaultDemoState)
    builder.add_node("research", research)
    builder.add_node("summarize", summarize)
    builder.add_edge(START, "research")
    builder.add_edge("research", "summarize")
    builder.add_edge("summarize", END)
    return builder.compile(checkpointer=checkpointer or MemorySaver())
