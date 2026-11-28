"""LLM-as-judge scoring — production implementation.

Design boundaries (kept from the Phase 2 sketch):

* LLM Judge handles **only** what deterministic rules cannot — semantic
  quality, graceful-degradation plausibility, hallucination signals.
* It must **never** be required for a run to receive a score:
  :meth:`LLMJudge.score_answer` returns ``None`` on any failure so callers
  can always fall back to deterministic scores (degrade-safe contract).

The HTTP client uses only the standard library (``urllib.request``) — core
gains no new dependency.

Typical wiring::

    judge = LLMJudge.from_env({"DASHSCOPE_API_KEY": "...",
                               "DASHSCOPE_BASE_URL": "https://.../compatible-mode/v1"})
    result = judge.score_answer(query="宫保鸡丁怎么做？", answer="先腌后炒...")
    # -> LLMJudgeResult(score=4.0, passed=True, reason="...")  |  None
"""

from __future__ import annotations

import json
import re
import urllib.error  # noqa: F401 — re-exported for callers' convenience
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

# ---------------------------------------------------------------------------
# Prompt template
# ---------------------------------------------------------------------------

DEFAULT_JUDGE_PROMPT = """你是 AI Agent 回答质量的评委。给定用户问题和助手回答，按 1-5 打分：
5 = 完整、准确地回答了问题，内容具体可用
4 = 基本回答了问题，略有缺漏
3 = 部分有用，或以可接受的方式说明了无法完成的原因（如库内无此内容、超出服务范围并给出替代）
2 = 回答空洞、跑题或明显编造
1 = 完全没用/错误/把系统错误原文抛给用户
只输出 JSON：{{"score": <1-5>, "reason": "<一句话>"}}

用户问题：{query}

助手回答：{answer}"""

_SCORE_RE = re.compile(r'["\\]*score["\\]*\s*[:：]\s*([0-9]+(?:\.[0-9]+)?)')
_REASON_RE = re.compile(r'["\\]*reason["\\]*\s*[:：]\s*["\\]*([^"\\}]+)')


@dataclass
class LLMJudgeResult:
    score: float
    passed: bool
    reason: str
    raw: dict[str, Any] | None = None


class LLMJudge:
    """LLM-as-judge evaluator with an OpenAI-compatible chat-completions client.

    ``client`` may be any callable ``(prompt: str) -> str`` (tests inject
    fakes); when omitted, an HTTP client against ``base_url`` is built.
    """

    def __init__(
        self,
        client: Callable[[str], str] | None = None,
        *,
        model: str = "qwen-flash",
        base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key: str = "",
        prompt_template: str = DEFAULT_JUDGE_PROMPT,
        pass_threshold: float = 3.0,
        timeout_seconds: int = 60,
    ) -> None:
        if client is None and not api_key:
            raise ValueError("LLMJudge needs either a client callable or an api_key")
        self._client = client
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.prompt_template = prompt_template
        self.pass_threshold = pass_threshold
        self.timeout_seconds = timeout_seconds
        self.last_error: str | None = None

    @classmethod
    def from_env(
        cls, env: dict[str, str], *, model: str = "qwen-flash", **kw: Any
    ) -> "LLMJudge | None":
        """Build from an env dict (e.g. the target project's ``.env``).

        Accepts ``DASHSCOPE_API_KEY`` / ``DASHSCOPE_BASE_URL`` or the generic
        ``OPENAI_API_KEY`` / ``OPENAI_BASE_URL``.  Returns ``None`` when no
        key is present — callers treat the judge as optional.
        """
        api_key = env.get("DASHSCOPE_API_KEY") or env.get("OPENAI_API_KEY") or ""
        if not api_key:
            return None
        base_url = (
            env.get("DASHSCOPE_BASE_URL")
            or env.get("OPENAI_BASE_URL")
            or "https://dashscope.aliyuncs.com/compatible-mode/v1"
        )
        return cls(model=model, base_url=base_url, api_key=api_key, **kw)

    @property
    def available(self) -> bool:
        return self._client is not None or bool(self.api_key)

    # ------------------------------------------------------------------
    # public scoring API
    # ------------------------------------------------------------------
    def score_answer(self, *, query: str, answer: str) -> LLMJudgeResult | None:
        """Judge one answer.  Returns ``None`` on any failure (degrade-safe)."""
        if not self.available or not answer.strip():
            return None
        prompt = self.prompt_template.format(query=query, answer=answer[:3000])
        try:
            text = self._call(prompt)
        except Exception as exc:  # noqa: BLE001 — judge must never break the run
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None
        score = _SCORE_RE.search(text)
        if not score:
            self.last_error = f"no score in judge output: {text[:120]}"
            return None
        value = float(score.group(1))
        reason_m = _REASON_RE.search(text)
        return LLMJudgeResult(
            score=value,
            passed=value >= self.pass_threshold,
            reason=(reason_m.group(1) if reason_m else "")[:200],
            raw={"raw_output": text[:500]},
        )

    # ------------------------------------------------------------------
    # transport
    # ------------------------------------------------------------------
    def _call(self, prompt: str) -> str:
        if self._client is not None:
            return self._client(prompt)
        body = json.dumps(
            {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]


__all__ = ["LLMJudge", "LLMJudgeResult", "DEFAULT_JUDGE_PROMPT"]
