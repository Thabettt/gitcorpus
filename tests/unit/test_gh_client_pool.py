"""`request_with_retry` with a token pool: one lease per attempt."""

from __future__ import annotations

import httpx
import pytest

from discover.pipeline import Deps
from lib.gh_client import request_with_retry
from lib.token_pool import TokenPool, search_policy

URL = "https://api.github.com/graphql"


class _Clock:
    def __init__(self, start: float) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value


def _pool(handlers, monkeypatch, *, limiter=None):
    clock = _Clock(1000.0)
    wall = _Clock(1_700_000_000.0)
    deps = [
        Deps(
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            engine=None,
            limiter=limiter,
            token_fp=f"fp-{index}",
        )
        for index, handler in enumerate(handlers)
    ]
    pool = TokenPool(deps, search_policy(10), clock=clock, wall_clock=wall)

    def advance(timeout=None):
        clock.value += 120.0
        wall.value += 120.0
        return False

    monkeypatch.setattr(pool._condition, "wait", advance)
    return pool


def _ok(request):
    return httpx.Response(200, json={"data": {}}, headers={"x-ratelimit-resource": "graphql"})


def _call(pool, sleeps, **kwargs):
    return request_with_retry(
        pool,
        "POST",
        URL,
        json_body={"query": "{ viewer { login } }"},
        sleep=sleeps.append,
        now=lambda: 1000.0,
        jitter=lambda: 0.0,
        **kwargs,
    )


def test_pooled_request_leases_per_attempt_and_observes(monkeypatch):
    pool = _pool([_ok] * 4, monkeypatch)
    seen: list[str] = []
    real_observe = pool.observe
    monkeypatch.setattr(
        pool,
        "observe",
        lambda fp, response, phase: (seen.append(fp), real_observe(fp, response, phase)),
    )
    try:
        response = _call(pool, [])
        assert response.status_code == 200
        assert len(seen) == 1 and seen[0].startswith("fp-")
        assert all(slot.active == 0 for slot in pool._slots)
        assert sum(slot.dispatches for slot in pool._slots) == 1
    finally:
        pool.close()


def test_pooled_retry_after_403_moves_to_another_token(monkeypatch):
    used: list[int] = []

    def handler_for(index):
        def handler(request):
            used.append(index)
            if index == 0:
                return httpx.Response(
                    403,
                    json={"message": "You have exceeded a secondary rate limit"},
                    headers={"retry-after": "1"},
                )
            return _ok(request)

        return handler

    pool = _pool([handler_for(index) for index in range(4)], monkeypatch)
    sleeps: list[float] = []
    try:
        response = _call(pool, sleeps)
        assert response.status_code == 200
        assert used[0] == 0 and used[1] != 0
        assert sleeps == [], "the pool waits, not request_with_retry"
    finally:
        pool.close()


def test_pooled_plain_403_is_returned_without_rotation(monkeypatch):
    used: list[int] = []

    def handler_for(index):
        def handler(request):
            used.append(index)
            return httpx.Response(403, json={"message": "Repository access blocked"})

        return handler

    pool = _pool([handler_for(index) for index in range(4)], monkeypatch)
    sleeps: list[float] = []
    try:
        response = _call(pool, sleeps, max_attempts=3)
        assert response.status_code == 403
        assert len(used) == 3, "same retry count as a single-token request"
        assert len(sleeps) == 2, "plain 403s keep the classifier's backoff"
        assert all(slot.secondary_hits == 0 for slot in pool._slots)
        assert all(slot.cooldown_until == 0.0 for slot in pool._slots)
    finally:
        pool.close()


def test_pooled_waits_when_every_token_is_excluded(monkeypatch):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] <= 4:
            return httpx.Response(429, json={"message": "rate limit"}, headers={"retry-after": "2"})
        return _ok(request)

    pool = _pool([handler] * 4, monkeypatch)
    try:
        response = _call(pool, [], max_attempts=6)
        assert response.status_code == 200
        assert calls["n"] == 5
    finally:
        pool.close()


def test_pooled_lease_released_on_transport_error(monkeypatch):
    def broken(request):
        raise httpx.ConnectError("boom", request=request)

    pool = _pool([broken] * 4, monkeypatch)
    try:
        with pytest.raises(httpx.ConnectError):
            _call(pool, [], max_attempts=1)
        assert all(slot.active == 0 for slot in pool._slots)
    finally:
        pool.close()


class _RecordingLimiter:
    deadline = None

    def __init__(self) -> None:
        self.acquired: list[str] = []
        self.released: list[str] = []

    def acquire(self, resource, key, now):
        self.acquired.append(key)

        class _Ok:
            allowed = True
            retry_after = None

        return _Ok()

    def release(self, resource, key):
        self.released.append(key)

    def update_from_headers(self, resource, key, headers, now):
        return None

    def pause_at_least(self, resource, key, wait, now):
        return None


def test_pooled_limiter_keyed_by_leased_fingerprint(monkeypatch):
    limiter = _RecordingLimiter()
    pool = _pool([_ok] * 4, monkeypatch, limiter=limiter)
    try:
        _call(pool, [], limiter=limiter)
        assert len(limiter.acquired) == 1
        assert limiter.acquired == limiter.released
        assert limiter.acquired[0] in pool.fingerprints
    finally:
        pool.close()
