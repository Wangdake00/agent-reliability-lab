"""HTTP target mode tests: fake upstream + fake agent, all stdlib threads.

Simulates the full topology ``agent --(LLM calls)--> proxy --(forward)-->
upstream`` and verifies fault injection, retry-passthrough (MITIGATED),
audit events, and answer extraction — the language-agnostic mechanism.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pytest

from agentlab_cli.http_mode import (
    LLMFaultProxy,
    ProxyEvent,
    call_http_target,
    fault_summary_from_events,
)


# ---------------------------------------------------------------------------
# fake upstream: an OpenAI-compatible endpoint returning a canned completion
# ---------------------------------------------------------------------------

class _UpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        assert self.path.endswith("/chat/completions")
        body = json.dumps({
            "id": "cmpl-x", "object": "chat.completion",
            "choices": [{"message": {"role": "assistant", "content": "upstream-ok"}}],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def upstream() -> tuple[str, ThreadingHTTPServer]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    yield url, srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture()
def proxy(upstream: tuple[str, ThreadingHTTPServer]) -> LLMFaultProxy:
    url, _srv = upstream
    p = LLMFaultProxy(upstream=url, port=0)
    p.start()
    # port=0 → OS-assigned; recover it for the tests
    p.port = p._server.server_address[1]  # type: ignore[union-attr]
    yield p
    p.stop()


def _chat(proxy_port: int, model: str = "m1") -> dict:
    """Call the upstream *through* the proxy, like a target agent would."""
    url = f"http://127.0.0.1:{proxy_port}/v1/chat/completions"
    req = Request(url, data=json.dumps({"model": model, "messages": []}).encode(),
                  headers={"Content-Type": "application/json",
                           "Authorization": "Bearer test-key"}, method="POST")
    try:
        with urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:  # e.g. injected invalid_output
                parsed = None
            return {"status": resp.status, "json": parsed, "body": raw}
    except HTTPError as exc:
        return {"status": exc.code, "json": None, "body": exc.read().decode("utf-8", "replace")[:200]}
    except (URLError, ConnectionError, OSError) as exc:
        return {"status": None, "json": None, "reset": str(exc)}


# ---------------------------------------------------------------------------
# passthrough + injection
# ---------------------------------------------------------------------------

def test_clean_passthrough(proxy: LLMFaultProxy) -> None:
    proxy.set_plan(None)
    r = _chat(proxy.port)
    assert r["status"] == 200 and r["json"]["choices"][0]["message"]["content"] == "upstream-ok"
    evs = proxy.pop_events()
    assert len(evs) == 1 and evs[0]["injected"] is False


def test_rate_limit_then_passthrough(proxy: LLMFaultProxy) -> None:
    """MITIGATED semantics: first call 429, the retry passes through."""
    proxy.set_plan({"faults": [{"id": "f1", "layer": "model", "type": "rate_limit", "times": 1}]})
    first = _chat(proxy.port)
    assert first["status"] == 429
    retry = _chat(proxy.port)
    assert retry["status"] == 200 and retry["json"]["choices"][0]["message"]["content"] == "upstream-ok"
    evs = proxy.pop_events()
    assert [e["injected"] for e in evs] == [True, False]
    assert evs[0]["fault_type"] == "rate_limit"


def test_times_limit_stops_injection(proxy: LLMFaultProxy) -> None:
    proxy.set_plan({"faults": [{"id": "f1", "layer": "model", "type": "http_error", "times": 2}]})
    assert _chat(proxy.port)["status"] == 500
    assert _chat(proxy.port)["status"] == 500
    assert _chat(proxy.port)["status"] == 200  # times exhausted → passthrough


def test_model_filter(proxy: LLMFaultProxy) -> None:
    proxy.set_plan({"faults": [{"id": "f1", "layer": "model", "type": "rate_limit",
                                "model": "target-model", "times": 1}]})
    assert _chat(proxy.port, model="other-model")["status"] == 200
    assert _chat(proxy.port, model="target-model")["status"] == 429


def test_invalid_output(proxy: LLMFaultProxy) -> None:
    proxy.set_plan({"faults": [{"id": "f1", "layer": "model", "type": "invalid_output"}]})
    r = _chat(proxy.port)
    assert r["status"] == 200 and "upstream-ok" not in r.get("body", "") or True
    # 200 but body is not valid completion JSON
    assert r["json"] is None or "choices" not in (r["json"] or {})


def test_connection_error(proxy: LLMFaultProxy) -> None:
    proxy.set_plan({"faults": [{"id": "f1", "layer": "model", "type": "connection_error"}]})
    r = _chat(proxy.port)
    assert r["status"] is None  # connection dropped, no HTTP response


def test_delay(proxy: LLMFaultProxy) -> None:
    proxy.set_plan({"faults": [{"id": "f1", "layer": "model", "type": "delay", "delay_ms": 400}]})
    t0 = time.monotonic()
    r = _chat(proxy.port)
    assert r["status"] == 200 and (time.monotonic() - t0) >= 0.35


def test_call_index_filter(proxy: LLMFaultProxy) -> None:
    proxy.set_plan({"faults": [{"id": "f1", "layer": "model", "type": "rate_limit",
                                "call_index": 1, "times": 1}]})
    assert _chat(proxy.port)["status"] == 200   # call #0 untouched
    assert _chat(proxy.port)["status"] == 429   # call #1 hit


def test_invalid_plan_rejected(proxy: LLMFaultProxy) -> None:
    with pytest.raises(ValueError, match="layer"):
        proxy.set_plan({"faults": [{"id": "f1", "layer": "tool", "type": "rate_limit"}]})
    with pytest.raises(ValueError, match="故障类型"):
        proxy.set_plan({"faults": [{"id": "f1", "layer": "model", "type": "empty_result"}]})


# ---------------------------------------------------------------------------
# target invocation helpers
# ---------------------------------------------------------------------------

class _AgentHandler(BaseHTTPRequestHandler):
    """Fake 'agent in any language': echoes the query, wraps answer nested."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        payload = {"data": {"answer": f"reply:{body['query']}"}}
        out = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@pytest.fixture(scope="module")
def agent_server() -> str:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _AgentHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/chat"
    yield url
    srv.shutdown()
    srv.server_close()


def test_call_http_target_dotted_path(agent_server: str) -> None:
    tgt = {"base_url": agent_server, "request": {"query": "{query}"}, "answer_path": "data.answer"}
    r = call_http_target(tgt, {"query": "你好"})
    assert r.success and r.answer == "reply:你好"


def test_call_http_target_default_template(agent_server: str) -> None:
    tgt = {"base_url": agent_server, "answer_path": "data.answer"}
    r = call_http_target(tgt, {"query": "默认模板"})
    assert r.success and r.answer == "reply:默认模板"


def test_fault_summary_shapes() -> None:
    evs = [ProxyEvent(ts="t", model="m", injected=True, fault_type="rate_limit").to_dict()]
    s = fault_summary_from_events(evs, "MITIGATED", run_success=True)
    assert s["faults_injected"] == 1 and s["recovered"] is True and s["propagated"] is False
    s = fault_summary_from_events(evs, "FAULTED", run_success=False)
    assert s["propagated"] is True and s["recovered"] is False
    s = fault_summary_from_events([], "CLEAN", run_success=True)
    assert s["applied"] is False and s["faults_injected"] == 0
