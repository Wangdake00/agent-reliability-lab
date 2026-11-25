"""Shared helpers for Phase 0 verification scripts."""

from __future__ import annotations

from agentlab.models.domain import TestCase


def make_case(query: str = "beijing-3day") -> TestCase:
    """Build a minimal deterministic test case for the demo agent."""
    return TestCase(
        suite_id="phase0-suite",
        title=f"case-{query}",
        input={"query": query},
    )


def node_sequence(trajectory: list[dict]) -> list[str]:
    """Flatten a checkpoint-history trajectory into a node-name sequence."""
    nodes: list[str] = []
    for snap in trajectory:
        for entry in snap.get("values", {}).get("trace", []) or []:
            name = entry.get("node") or entry.get("event")
            if name:
                nodes.append(name)
    return nodes
