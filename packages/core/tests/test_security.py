"""Unit tests for Phase 3 safety primitives — no database required.

Covers:
    * redaction of PII / credentials (including nested dicts and secret keys)
    * tool allowlist / denylist and default write-tool rejection
    * experiment budget parsing, enforcement and usage accumulation
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from agentlab.security.budget import Budget, BudgetTracker
from agentlab.security.redaction import REDACTED, redact_data, redact_text
from agentlab.security.tool_policy import (
    ToolNotAllowedError,
    ToolPolicy,
    is_write_tool,
)

# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

def test_redact_text_masks_pii_and_credentials() -> None:
    raw = (
        "contact alice@example.com or 13812345678, "
        "id 110105199003071234, key sk-abcdefgh12345678, "
        "header Bearer abcdef1234567890, api_key=topsecret"
    )
    out = redact_text(raw)

    assert "alice@example.com" not in out
    assert "13812345678" not in out
    assert "110105199003071234" not in out
    assert "sk-abcdefgh12345678" not in out
    assert "abcdef1234567890" not in out
    assert "topsecret" not in out
    for marker in ("[REDACTED:EMAIL]", "[REDACTED:PHONE]", "[REDACTED:ID_CARD]",
                   "[REDACTED:API_KEY]", "[REDACTED:TOKEN]", "[REDACTED]"):
        assert marker in out


def test_redact_data_is_recursive_and_masks_sensitive_keys() -> None:
    payload = {
        "query": "call 13812345678",
        "password": "p@ssw0rd",
        "nested": {"email": "bob@example.com", "token": "abc"},
        "items": [{"note": "sk-live-1234567890"}],
    }
    out = redact_data(payload)

    assert out["password"] == REDACTED
    assert out["nested"]["token"] == REDACTED
    assert out["nested"]["email"] == "[REDACTED:EMAIL]"
    assert "13812345678" not in out["query"]
    assert "sk-live-1234567890" not in out["items"][0]["note"]
    # 原对象不被原地修改
    assert payload["password"] == "p@ssw0rd"


def test_redact_data_can_be_disabled() -> None:
    payload = {"email": "bob@example.com"}
    assert redact_data(payload, enabled=False) == payload


# ---------------------------------------------------------------------------
# Tool policy
# ---------------------------------------------------------------------------

def test_allowlisted_read_tools_pass() -> None:
    policy = ToolPolicy.from_config("search_pois,lookup_documents")
    policy.check("search_pois")
    policy.check("lookup_documents")
    assert policy.is_allowed("search_pois")


def test_tool_outside_allowlist_is_rejected() -> None:
    policy = ToolPolicy.from_config("search_pois")
    with pytest.raises(ToolNotAllowedError):
        policy.check("send_email")


def test_write_tools_are_rejected_by_default() -> None:
    policy = ToolPolicy.from_config(None)
    for name in ("delete_user", "update_order", "shell_exec", "pay_invoice"):
        assert is_write_tool(name)
        with pytest.raises(ToolNotAllowedError):
            policy.check(name)
    assert not is_write_tool("search_pois")
    policy.check("search_pois")


def test_explicit_denylist_wins() -> None:
    policy = ToolPolicy.from_config("search_pois", denylist="search_pois")
    with pytest.raises(ToolNotAllowedError):
        policy.check("search_pois")


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------

def test_budget_max_runs_enforced() -> None:
    tracker = BudgetTracker(Budget.from_mapping({"max_runs": 2}))
    assert tracker.can_start().allowed
    tracker.mark_started()
    assert tracker.can_start().allowed
    tracker.mark_started()

    decision = tracker.can_start()
    assert decision.allowed is False
    assert any("max_runs=2" in item for item in decision.exceeded)
    assert "budget exceeded" in (decision.reason or "")


def test_budget_cost_and_duration_accumulate() -> None:
    tracker = BudgetTracker(
        Budget.from_mapping({"max_cost_usd": 1.0, "max_duration_seconds": 2.0})
    )
    tracker.record(duration_ms=1500, cost_usd=0.6, input_tokens=10, output_tokens=5)
    assert tracker.usage.tokens == 15
    assert tracker.can_start().allowed

    tracker.record(duration_ms=600, cost_usd=0.5)
    decision = tracker.can_start()
    assert decision.allowed is False
    assert any("max_cost_usd" in item for item in decision.exceeded)
    assert any("max_duration_seconds" in item for item in decision.exceeded)
    assert tracker.snapshot()["runs_started"] == 0


def test_experiment_budget_overrides_settings_defaults() -> None:
    settings = SimpleNamespace(
        default_max_runs=200,
        default_max_cost_usd=5.0,
        default_max_duration_seconds=1800,
        default_max_tokens=None,
    )
    budget = Budget.from_settings(settings, {"budget": {"max_runs": 3}})
    assert budget is not None
    assert budget.max_runs == 3
    assert budget.max_cost_usd is None

    fallback = Budget.from_settings(settings, {})
    assert fallback is not None
    assert fallback.max_runs == 200
    assert fallback.max_cost_usd == 5.0


def test_unlimited_budget_allows_everything() -> None:
    tracker = BudgetTracker(None)
    for _ in range(100):
        assert tracker.can_start().allowed
        tracker.mark_started()
