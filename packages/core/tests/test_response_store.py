from __future__ import annotations

import json
from typing import Any

import pytest
from agentlab.recording.response_store import RecordedResponse, RedisRecordingStore
from redis.exceptions import RedisError


class _FakePipeline:
    def __init__(self, client: _FakeRedis) -> None:
        self._client = client
        self._operations: list[tuple[str, tuple[Any, ...]]] = []

    def hset(self, *args: Any) -> _FakePipeline:
        self._operations.append(("hset", args))
        return self

    def expire(self, *args: Any) -> _FakePipeline:
        self._operations.append(("expire", args))
        return self

    def execute(self) -> list[Any]:
        return [getattr(self._client, name)(*args) for name, args in self._operations]


class _FakeRedis:
    def __init__(
        self,
        hashes: dict[str, dict[str, bytes]],
        expirations: list[tuple[str, int]],
    ) -> None:
        self._hashes = hashes
        self._expirations = expirations

    def pipeline(self, transaction: bool) -> _FakePipeline:
        assert transaction is True
        return _FakePipeline(self)

    def hset(self, key: str, field: str, value: bytes) -> None:
        self._hashes.setdefault(key, {})[field] = value

    def hget(self, key: str, field: str) -> bytes | None:
        return self._hashes.get(key, {}).get(field)

    def expire(self, key: str, ttl_seconds: int) -> None:
        self._expirations.append((key, ttl_seconds))

    def delete(self, key: str) -> None:
        self._hashes.pop(key, None)


def _response(key: str = "response-key", value: str = "first") -> RecordedResponse:
    return RecordedResponse(
        key=key,
        target="tool:search_pois",
        node="research",
        call_index=0,
        call_args_hash="args-hash",
        response_json=json.dumps({"value": value}),
        recorded_at="2026-01-01T00:00:00Z",
        source="clean",
    )


def test_redis_store_shares_overwrites_and_expires_records() -> None:
    hashes: dict[str, dict[str, bytes]] = {}
    expirations: list[tuple[str, int]] = []
    first = RedisRecordingStore(
        client=_FakeRedis(hashes, expirations), ttl_seconds=120
    )
    second = RedisRecordingStore(
        client=_FakeRedis(hashes, expirations), ttl_seconds=120
    )

    original = _response()
    first.record("exp-1", original)
    assert second.lookup("exp-1", original.key) == original

    updated = _response(value="updated")
    second.record("exp-1", updated)
    assert first.lookup("exp-1", original.key) == updated
    assert expirations == [
        ("agentlab:recording:exp-1", 120),
        ("agentlab:recording:exp-1", 120),
    ]


def test_redis_store_clear_is_scoped_to_one_experiment() -> None:
    hashes: dict[str, dict[str, bytes]] = {}
    store = RedisRecordingStore(
        client=_FakeRedis(hashes, []), ttl_seconds=60
    )
    store.record("exp-1", _response(value="one"))
    store.record("exp-2", _response(value="two"))

    store.clear("exp-1")

    assert store.lookup("exp-1", "response-key") is None
    assert store.lookup("exp-2", "response-key") == _response(value="two")


def test_redis_store_zero_ttl_disables_expiry() -> None:
    expirations: list[tuple[str, int]] = []
    store = RedisRecordingStore(
        client=_FakeRedis({}, expirations), ttl_seconds=0
    )

    store.record("exp-1", _response())

    assert expirations == []


class _UnavailableRedis:
    def pipeline(self, transaction: bool) -> Any:
        raise RedisError("redis unavailable")

    def hget(self, key: str, field: str) -> None:
        raise RedisError("redis unavailable")

    def delete(self, key: str) -> None:
        raise RedisError("redis unavailable")


def test_redis_errors_propagate_without_memory_fallback() -> None:
    store = RedisRecordingStore(client=_UnavailableRedis())

    with pytest.raises(RedisError, match="redis unavailable"):
        store.record("exp-1", _response())
    with pytest.raises(RedisError, match="redis unavailable"):
        store.lookup("exp-1", "response-key")
    with pytest.raises(RedisError, match="redis unavailable"):
        store.clear("exp-1")
