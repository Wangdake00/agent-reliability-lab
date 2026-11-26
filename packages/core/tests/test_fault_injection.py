"""Unit tests for the fault injection engine (Phase 0.3).

These tests verify the deterministic contract of FaultInjectionEngine without
requiring LangGraph or a database:
    * empty plan never faults
    * exact target match (node + tool + call_index)
    * ``times=1`` injects only once and never re-fires on retry
    * call_index selection fires only at the configured index
    * apply() emits a FAULT_HIT audit event with correct metadata
"""

from __future__ import annotations

import pytest

from agentlab.engine.fault_injection import (
    CallContext,
    FaultInjectionEngine,
    FaultRunState,
)
from agentlab.enums import FaultLayer, FaultType
from agentlab.models.domain import FaultPlan, FaultSpec, FaultTarget


def _plan(specs: list[FaultSpec]) -> FaultPlan:
    return FaultPlan(name="test-plan", faults=specs)


def _spec(**overrides) -> FaultSpec:
    base = dict(
        layer=FaultLayer.TOOL,
        type=FaultType.TOOL_TIMEOUT,
        target=FaultTarget(node="research", tool="search_pois", call_index=0),
        delay_ms=100,
    )
    base.update(overrides)
    return FaultSpec(**base)


def test_empty_plan_never_faults() -> None:
    engine = FaultInjectionEngine(None)
    state = FaultRunState()
    ctx = CallContext(layer=FaultLayer.TOOL, node="research", tool="search_pois", call_index=0)
    assert engine.decide(ctx, state) is None


def test_no_plan_object_never_faults() -> None:
    engine = FaultInjectionEngine(_plan([]))
    state = FaultRunState()
    ctx = CallContext(layer=FaultLayer.TOOL, tool="search_pois", call_index=0)
    assert engine.decide(ctx, state) is None


def test_exact_match_fires_once() -> None:
    spec = _spec()
    engine = FaultInjectionEngine(_plan([spec]))
    state = FaultRunState()
    ctx = CallContext(layer=FaultLayer.TOOL, node="research", tool="search_pois", call_index=0)

    first = engine.decide(ctx, state)
    assert first is not None
    assert state.times_injected[spec.id] == 1

    # Same call_index again (e.g. a retry) must NOT re-fire — call_index is monotonic.
    second = engine.decide(ctx, state)
    assert second is None
    assert state.times_injected[spec.id] == 1


def test_call_index_selection() -> None:
    """Fault targets call_index=2; only the 3rd matching call should fire."""
    spec = _spec(target=FaultTarget(node="research", tool="search_pois", call_index=2))
    engine = FaultInjectionEngine(_plan([spec]))
    state = FaultRunState()

    fired_at: list[int] = []
    for i in range(5):
        ctx = CallContext(
            layer=FaultLayer.TOOL, node="research", tool="search_pois", call_index=i
        )
        if engine.decide(ctx, state) is not None:
            fired_at.append(i)

    assert fired_at == [2]


def test_tool_name_filter() -> None:
    spec = _spec(target=FaultTarget(tool="search_pois"))
    engine = FaultInjectionEngine(_plan([spec]))
    state = FaultRunState()

    wrong = CallContext(layer=FaultLayer.TOOL, tool="filter_pois", call_index=0)
    assert engine.decide(wrong, state) is None

    right = CallContext(layer=FaultLayer.TOOL, tool="search_pois", call_index=0)
    assert engine.decide(right, state) is not None


def test_layer_filter() -> None:
    """A tool-layer fault must not fire on a model-layer call."""
    spec = _spec(target=FaultTarget(tool="search_pois"))
    engine = FaultInjectionEngine(_plan([spec]))
    state = FaultRunState()
    model_ctx = CallContext(layer=FaultLayer.MODEL, model="gpt-4o", call_index=0)
    assert engine.decide(model_ctx, state) is None


def test_times_two_fires_twice_then_stops() -> None:
    spec = _spec(target=FaultTarget(tool="search_pois"), times=2)
    engine = FaultInjectionEngine(_plan([spec]))
    state = FaultRunState()

    hits = 0
    for i in range(5):
        ctx = CallContext(layer=FaultLayer.TOOL, tool="search_pois", call_index=i)
        if engine.decide(ctx, state) is not None:
            hits += 1
    assert hits == 2
    assert state.times_injected[spec.id] == 2


@pytest.mark.asyncio
async def test_apply_emits_audit_event() -> None:
    spec = _spec(target=FaultTarget(tool="search_pois"), delay_ms=30)
    engine = FaultInjectionEngine(_plan([spec]))
    state = FaultRunState()
    ctx = CallContext(layer=FaultLayer.TOOL, node="research", tool="search_pois", call_index=0)

    fault, event = await engine.apply(
        ctx, state, run_id="run-001", request_digest="digest-abc"
    )

    assert fault is not None
    assert event is not None
    assert event.event_type.value == "fault_hit"
    assert event.run_id == "run-001"
    assert event.fault_id == spec.id
    assert event.call_index == 0
    assert event.payload["actual_injection_count"] == 1
    assert event.payload["expected_times"] == 1
    assert event.payload["expected_trigger"] is True
    assert event.payload["request_digest_before"] == "digest-abc"


@pytest.mark.asyncio
async def test_miss_event_for_unmatched_call() -> None:
    engine = FaultInjectionEngine(_plan([_spec(target=FaultTarget(tool="search_pois"))]))
    state = FaultRunState()
    ctx = CallContext(layer=FaultLayer.TOOL, tool="other_tool", call_index=0)

    fault, event = await engine.apply(ctx, state, run_id="run-001")
    assert fault is None
    assert event is None  # apply() returns no event on miss

    # Caller can explicitly record a miss for audit completeness:
    miss = FaultInjectionEngine.miss_event(ctx, "run-001", reason="tool mismatch")
    assert miss.event_type.value == "fault_missed"
    assert miss.payload["reason"] == "tool mismatch"


def _retrieval_spec(ft: FaultType, index: str = "poi_index") -> FaultSpec:
    return FaultSpec(
        layer=FaultLayer.RETRIEVAL,
        type=ft,
        target=FaultTarget(node="research", index=index, call_index=0),
    )


@pytest.mark.parametrize(
    ("ft", "expected_kind"),
    [
        (FaultType.RETRIEVAL_EMPTY, "empty"),
        (FaultType.RETRIEVAL_WRONG, "wrong"),
        (FaultType.RETRIEVAL_DUPLICATE, "duplicate"),
        (FaultType.RETRIEVAL_STALE, "stale"),
    ],
)
def test_retrieval_fault_types(ft: FaultType, expected_kind: str) -> None:
    spec = _retrieval_spec(ft)
    engine = FaultInjectionEngine(_plan([spec]))
    state = FaultRunState()
    ctx = CallContext(
        layer=FaultLayer.RETRIEVAL, node="research", index="poi_index", call_index=0
    )
    injected = engine.decide(ctx, state)
    assert injected is not None

    if expected_kind == "empty":
        assert injected.empty_result is True
    else:
        assert injected.invalid_output is not None
        assert injected.invalid_output["retrieval"] == expected_kind


def test_retrieval_index_filter() -> None:
    spec = _retrieval_spec(FaultType.RETRIEVAL_EMPTY, index="poi_index")
    engine = FaultInjectionEngine(_plan([spec]))
    state = FaultRunState()

    wrong = CallContext(
        layer=FaultLayer.RETRIEVAL, node="research", index="other_index", call_index=0
    )
    assert engine.decide(wrong, state) is None

    right = CallContext(
        layer=FaultLayer.RETRIEVAL, node="research", index="poi_index", call_index=0
    )
    assert engine.decide(right, state) is not None


def test_jitter_produces_delay_within_range() -> None:
    from agentlab.engine.fault_injection import InjectedFault

    f = InjectedFault(fault=_spec(), delay_ms=100, jitter_ms=20)
    for _ in range(50):
        d = f.effective_delay_ms()
        assert 80 <= d <= 120
