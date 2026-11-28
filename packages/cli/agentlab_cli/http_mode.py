"""HTTP target mode — evaluate any agent behind an HTTP endpoint.

Language-agnostic path: the target only needs to be a running HTTP server
(Java / Go / JS / Python — anything).  Fault injection happens at the LLM
API layer instead of inside the target process: a thread-based reverse
proxy sits between the target agent and its LLM provider, intercepting
``*/chat/completions`` calls and injecting faults per plan.  Everything
else (headers, auth, other paths) passes through untouched.

Target matrix config (``target.mode == "http"``)::

    {
      "mode": "http",
      "base_url": "http://127.0.0.1:9000/chat",
      "request":  {"query": "{query}"},          // POST body template
      "answer_path": "answer",                   // dotted path in response JSON
      "llm_upstream": "https://.../v1",          // where the proxy forwards
      "proxy_port": 18901,
      "timeout_seconds": 240
    }

The target agent's LLM base_url must point at ``http://127.0.0.1:<proxy_port>``
so its calls flow through the proxy.  CLEAN runs use an empty plan — the
proxy is pure passthrough, so baseline traffic is audited too.

Fault plan (same shape as spawn mode, ``layer`` is ``"model"`` only — tool
calls are not observable over HTTP)::

    {"faults": [{"id": "f1", "layer": "model", "type": "rate_limit",
                 "model": "qwen-flash", "times": 1}]}
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DEFAULT_PROXY_PORT = 18901

# Fault types the proxy can inject (subset of spawn-mode types that make
# sense at the HTTP layer).
PROXY_FAULT_TYPES = {"rate_limit", "http_error", "invalid_output", "connection_error", "delay", "timeout"}


@dataclass
class ProxyEvent:
    """One interception, injected or passed through (audit trail)."""

    ts: str
    model: str
    injected: bool
    fault_id: str = ""
    fault_type: str = ""
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class _ProxyFaultRuntime:
    """Minimal matcher for proxy injection: model / call_index / times."""

    def __init__(self, plan: dict[str, Any] | None) -> None:
        self.faults: list[dict[str, Any]] = []
        for f in (plan or {}).get("faults", []):
            if f.get("layer", "model") not in ("model", "llm"):
                raise ValueError(f"HTTP 模式故障计划只支持 layer=model，得到 {f.get('layer')!r}")
            if f.get("type") not in PROXY_FAULT_TYPES:
                raise ValueError(f"不支持的 HTTP 故障类型 {f.get('type')!r}，可选：{sorted(PROXY_FAULT_TYPES)}")
            self.faults.append(f)
        self._counters: dict[str, int] = {}
        self._fired: dict[str, int] = {}

    def decide(self, model: str) -> dict[str, Any] | None:
        for spec in self.faults:
            want = spec.get("model")
            if want is not None and want != model:
                continue
            idx = self._counters.get(model, 0)
            fid = spec.get("id") or spec.get("type", "")
            if self._fired.get(fid, 0) >= int(spec.get("times", 1)):
                continue
            # call_index filter: fault fires on the n-th (0-based) call
            want_ci = spec.get("call_index")
            if want_ci is not None and idx != int(want_ci):
                continue
            self._fired[fid] = self._fired.get(fid, 0) + 1
            decision = dict(spec)
            decision["_call_index"] = idx
            return decision
        return None

    def bump(self, model: str) -> None:
        self._counters[model] = self._counters.get(model, 0) + 1


class LLMFaultProxy:
    """Thread-based LLM reverse proxy with fault injection.

    Usage::

        proxy = LLMFaultProxy(upstream="https://host/v1", port=18901)
        proxy.start()
        proxy.set_plan(plan)          # per run; None/empty = passthrough
        ... target calls flow through ...
        proxy.events                  # audit trail
        proxy.stop()
    """

    def __init__(self, upstream: str, port: int = DEFAULT_PROXY_PORT) -> None:
        self.upstream = upstream.rstrip("/")
        self.port = port
        self.events: list[ProxyEvent] = []
        self._lock = threading.Lock()
        self._rt = _ProxyFaultRuntime(None)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:  # silence
                pass

            # Normalize: any incoming prefix (e.g. /v1/chat/completions) is
            # forwarded to <upstream>/chat/completions so the target's
            # LLM base_url can mirror the upstream path prefix without
            # double-path bugs (litellm-style convention).
            def do_POST(self) -> None:  # noqa: N802 — stdlib API
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                if self.path.endswith("/chat/completions"):
                    proxy._handle_chat(self, body)
                else:
                    proxy._forward(self, body)

            def do_GET(self) -> None:  # noqa: N802
                proxy._forward(self, b"")

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    # -- per-run control ----------------------------------------------------

    def set_plan(self, plan: dict[str, Any] | None) -> None:
        """Swap the fault plan (called before each run). Empty → passthrough."""
        with self._lock:
            self._rt = _ProxyFaultRuntime(plan)

    def reset(self) -> None:
        """Clear audit events (called before each run; set_plan makes a
        fresh runtime with fresh counters)."""
        with self._lock:
            self.events.clear()

    def pop_events(self) -> list[dict[str, Any]]:
        """Drain the audit trail (one call per run)."""
        with self._lock:
            evs = [e.to_dict() for e in self.events]
            self.events.clear()
            return evs

    # -- internals -----------------------------------------------------------

    def _handle_chat(self, handler: BaseHTTPRequestHandler, body: bytes) -> None:
        model = ""
        try:
            model = str(json.loads(body).get("model") or "")
        except Exception:  # noqa: BLE001 — malformed body still forwards
            pass
        with self._lock:
            decision = self._rt.decide(model)
            self._rt.bump(model)
        injected = decision is not None
        with self._lock:
            self.events.append(ProxyEvent(
                ts=time.strftime("%Y-%m-%dT%H:%M:%S"), model=model,
                injected=injected,
                fault_id=str(decision.get("id", "")) if decision else "",
                fault_type=str(decision.get("type", "")) if decision else "",
                detail=f"call#{decision.get('_call_index')}" if decision else "passthrough",
            ))

        if decision:
            ftype = decision["type"]
            if ftype in ("rate_limit", "http_error"):
                status = 429 if ftype == "rate_limit" else 500
                self._respond_json(handler, status, {
                    "error": {"message": decision.get("error_message")
                              or f"injected {ftype} by AgentLab proxy", "type": ftype}})
                return
            if ftype == "invalid_output":
                payload = decision.get("error_message") or "not-json{{ injected"
                data = payload.encode()
                handler.send_response(200)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Content-Length", str(len(data)))
                handler.end_headers()
                handler.wfile.write(data)
                return
            if ftype == "connection_error":
                # Abruptly close without a response → client sees a reset.
                handler.close_connection = True
                try:
                    handler.wfile.close()
                except Exception:  # noqa: BLE001
                    pass
                return
            # delay / timeout: sleep then forward (real latency, not a lie)
            time.sleep(int(decision.get("delay_ms") or 8000) / 1000)

        self._forward(handler, body, url_path="/chat/completions")

    def _forward(self, handler: BaseHTTPRequestHandler, body: bytes, url_path: str | None = None) -> None:
        url = self.upstream + (url_path if url_path is not None else handler.path)
        req = urllib.request.Request(url, data=body if body else None, method=handler.command)
        for key in ("Authorization", "Content-Type", "Accept"):
            if handler.headers.get(key):
                req.add_header(key, handler.headers[key])
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                self._respond(handler, resp.status, dict(resp.headers), resp.read())
        except urllib.error.HTTPError as exc:
            self._respond(handler, exc.code, dict(exc.headers or {}), exc.read())
        except Exception as exc:  # noqa: BLE001 — upstream unreachable
            self._respond_json(handler, 502, {"error": {"message": f"proxy upstream error: {exc}"}})

    @staticmethod
    def _respond(handler: BaseHTTPRequestHandler, status: int, headers: dict, payload: bytes) -> None:
        handler.send_response(status)
        for key, value in headers.items():
            if key.lower() in ("content-type", "content-length", "x-request-id"):
                handler.send_header(key, value)
        if "content-length" not in {k.lower() for k in headers}:
            handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    @staticmethod
    def _respond_json(handler: BaseHTTPRequestHandler, status: int, obj: dict) -> None:
        data = json.dumps(obj).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)


# ---------------------------------------------------------------------------
# HTTP target invocation
# ---------------------------------------------------------------------------

@dataclass
class HttpRunResult:
    success: bool
    answer: str = ""
    error: str = ""
    status_code: int | None = None


def call_http_target(tgt: dict[str, Any], case_input: dict[str, Any]) -> HttpRunResult:
    """POST one case to the target's HTTP endpoint and extract the answer.

    ``tgt.request`` is a body template where ``"{query}"`` is substituted;
    defaults to ``{"query": "{query}"}``.  ``answer_path`` is a dotted path
    into the JSON response (numeric segments index lists).
    """
    template = tgt.get("request") or {"query": "{query}"}
    body = _fill_template(template, case_input)
    timeout = int(tgt.get("timeout_seconds", 300))
    url = tgt["base_url"]
    try:
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            status = resp.status
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        return HttpRunResult(False, error=f"HTTP {exc.code}: {detail}", status_code=exc.code)
    except Exception as exc:  # noqa: BLE001
        return HttpRunResult(False, error=f"{type(exc).__name__}: {exc}")

    answer = _dig(payload, tgt.get("answer_path") or "answer")
    return HttpRunResult(True, answer=str(answer) if answer is not None else "", status_code=status)


def _fill_template(template: Any, case_input: dict[str, Any]) -> Any:
    if isinstance(template, str):
        out = template
        for key, value in case_input.items():
            out = out.replace("{" + key + "}", str(value))
        return out
    if isinstance(template, dict):
        return {k: _fill_template(v, case_input) for k, v in template.items()}
    if isinstance(template, list):
        return [_fill_template(v, case_input) for v in template]
    return template


def _dig(obj: Any, dotted: str) -> Any:
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        elif isinstance(cur, list) and part.lstrip("-").isdigit():
            idx = int(part)
            cur = cur[idx] if -len(cur) <= idx < len(cur) else None
        else:
            return None
    return cur


def fault_summary_from_events(events: list[dict[str, Any]], run_kind: str, run_success: bool) -> dict[str, Any]:
    """Shape proxy audit events into the fault_summary contract.

    recovered / propagated are derived from run outcome: MITIGATED run
    succeeded after injection → recovered; FAULTED run failed after
    injection → propagated out of the agent.
    """
    injected = [e for e in events if e.get("injected")]
    return {
        "applied": bool(injected),
        "faults_injected": len(injected),
        "fault_types": sorted({e["fault_type"] for e in injected if e.get("fault_type")}),
        "recovered": run_kind == "MITIGATED" and bool(injected) and run_success,
        "propagated": run_kind == "FAULTED" and bool(injected) and not run_success,
        "events": len(events),
    }
