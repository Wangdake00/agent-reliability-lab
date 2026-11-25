"""LLM-Judge scoring (Phase 2).

References:
    * langchain-ai/agentevals ``langchain/evals/trajectory/llm.py`` — the
      ``TRAJECTORY_ACCURACY_PROMPT`` template and the LLM-judge evaluator
      structure.  AgentLab can either import agentevals directly or reuse
      this prompt shape.
    * confident-ai/deepeval — same LLM-as-judge pattern for task completion.

Boundary (per the reference list):
    LLM Judge handles **only** what deterministic rules cannot — semantic
    conclusions, hallucination detection, answer faithfulness.  It must
    **never** be required for a run to receive a score: if the judge is
    unavailable, deterministic scores still stand.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# ---------------------------------------------------------------------------
# Prompt templates (agentevals-aligned)
# ---------------------------------------------------------------------------

TRAJECTORY_ACCURACY_PROMPT = """\
You are evaluating an AI agent's trajectory for correctness.

Expected behaviour:
{expected}

Actual trajectory (nodes, tool calls, outputs):
{trajectory}

Rate the agent's trajectory on a scale of 0 to 1, where 1 is perfect.
Consider:
1. Did the agent call the right tools in the right order?
2. Did it avoid unnecessary or forbidden actions?
3. Did it recover correctly from injected faults (if any)?
4. Is the final output grounded and correct?

Respond in JSON: {{"score": <float 0-1>, "passed": <bool>, "reason": "<string>"}}
"""

TASK_COMPLETION_PROMPT = """\
Did the agent complete the requested task?

Task: {task}
Final agent output: {output}

Respond in JSON: {{"score": <float 0-1>, "passed": <bool>, "reason": "<string>"}}
"""


@dataclass
class LLMJudgeResult:
    score: float
    passed: bool
    reason: str
    raw: dict[str, Any] | None = None


class LLMJudge:
    """LLM-as-judge evaluator (Phase 2 implementation).

    The judge is optional and degrade-safe: :meth:`evaluate` returns
    ``None`` if the model client is not configured, so callers can always
    fall back to deterministic scores.
    """

    def __init__(self, model_client: Any | None = None) -> None:
        # ``model_client`` is any callable: async (prompt: str) -> str
        self._client = model_client

    @property
    def available(self) -> bool:
        return self._client is not None

    async def evaluate(
        self,
        *,
        prompt: str,
        expected: str,
        trajectory: str,
        run_id: str,
    ) -> LLMJudgeResult | None:
        """Run the judge.  Returns None when no client is configured."""
        if self._client is None:
            return None
        # Phase 2: render prompt, call client, parse JSON, guard against
        # non-JSON output (treat a parse failure as "judge unavailable" →
        # return None, never fail the run).
        raise NotImplementedError("Phase 2: wire model_client and JSON parsing")
