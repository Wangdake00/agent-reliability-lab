"""Minimal demo HTTP agent — proves AgentLab's language-agnostic path.

This server stands in for "an agent written in any language": it accepts
``POST /chat`` with ``{"query": "..."}`` and answers by calling an
OpenAI-compatible LLM API.  Point its ``LLM_BASE_URL`` at the AgentLab
fault proxy and ``local run`` can evaluate + fault-inject it with zero
code changes (in production this would be a Java/Go/JS service).

Run::

    # terminal 1: demo agent, LLM pointed at the proxy (must exist while running;
    #             the CLI starts it lazily per matrix run — see smoke_matrix_http.json)
    LLM_BASE_URL=http://127.0.0.1:18901/v1 \
    LLM_API_KEY=$DASHSCOPE_API_KEY \
    LLM_MODEL=qwen-flash \
    uv run python examples/http_demo/agent_server.py

    # terminal 2:
    uv run agentlab local run examples/experiments/smoke_matrix_http.json
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:18901/v1")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen-flash")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        if not self.path.endswith("/chat"):
            self._json(404, {"error": "use POST /chat"})
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        query = str(body.get("query") or "")
        try:
            answer = self._ask_llm(query)
            self._json(200, {"answer": answer})
        except Exception as exc:  # noqa: BLE001 — surfaced to the evaluator
            self._json(500, {"answer": "", "error": f"{type(exc).__name__}: {exc}"})

    def _ask_llm(self, query: str) -> str:
        payload = json.dumps({
            "model": LLM_MODEL,
            "messages": [{"role": "user", "content": f"用一句话回答：{query}"}],
        }).encode()
        last_exc: Exception | None = None
        for attempt in range(2):  # one retry on transient failures (429/5xx)
            req = urllib.request.Request(
                f"{LLM_BASE_URL}/chat/completions",
                data=payload,
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {LLM_API_KEY}"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read())
                    return data["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code in (429, 500, 502, 503, 504):
                    continue  # transient → retry once
                raise
        raise last_exc  # type: ignore[misc]

    def _json(self, status: int, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    print(f"demo agent on http://127.0.0.1:9100/chat  (LLM via {LLM_BASE_URL}, model={LLM_MODEL})")
    ThreadingHTTPServer(("127.0.0.1", 9100), Handler).serve_forever()
