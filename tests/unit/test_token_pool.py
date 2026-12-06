from __future__ import annotations

import httpx
import pytest

from discover.pipeline import Deps
from lib.credentials import CredentialSource
from lib.token_pool import (
    DETECTION_POLICY,
    SingleCredential,
    TokenPool,
    _Budget,
    search_policy,
)

GRAPHQL = httpx.Request("POST", "https://api.github.com/graphql")


def _deps(index: int) -> Deps:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(request.url)

    return Deps(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        engine=None,
        token_fp=f"fingerprint-{index}",
    )


class _Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value


def _pool(policy, *, clock=None, wall_clock=None) -> TokenPool:
    kwargs = {}
    if clock is not None:
        kwargs["clock"] = clock
    if wall_clock is not None:
        kwargs["wall_clock"] = wall_clock
    return TokenPool([_deps(index) for index in range(4)], policy, **kwargs)


def _graphql_budget(pool: TokenPool, remaining: int, reset_at: float) -> None:
    for slot in pool._slots:
        slot.graphql = _Budget(remaining=remaining, reset_at=reset_at)


def test_burst_pacing_dispatches_without_interval_above_reserve():
    clock = _Clock()
    wall = _Clock(0.0)
    pool = _pool(search_policy(10), clock=clock, wall_clock=wall)
    _graphql_budget(pool, 4000, 3600.0)
    leases = [pool.lease(cost=(0.0, 1.0)) for _ in range(10)]
    try:
        assert len(leases) == 10
        assert all(slot.next_dispatch_at <= clock.value for slot in pool._slots)
    finally:
        for lease in leases:
            lease.release()
        pool.close()


def test_burst_pacing_waits_for_reset_at_reserve(monkeypatch):
    clock = _Clock()
    wall = _Clock(0.0)
    pool = _pool(search_policy(10), clock=clock, wall_clock=wall)
    _graphql_budget(pool, 400, 30.0)
    waits: list[float] = []

    def advance(timeout=None):
        waits.append(timeout)
        clock.value += 31.0
        wall.value += 31.0
        for slot in pool._slots:
            slot.graphql = _Budget(remaining=5000, reset_at=3600.0)
        return False

    monkeypatch.setattr(pool._condition, "wait", advance)
    lease = pool.lease(cost=(0.0, 1.0))
    try:
        assert waits, "lease must wait while every token sits at the reserve"
    finally:
        lease.release()
        pool.close()


def test_even_pacing_unchanged():
    wall = _Clock(0.0)
    clock = _Clock()
    pool = _pool(DETECTION_POLICY, clock=clock, wall_clock=wall)
    _graphql_budget(pool, 5000, 3600.0)
    lease = pool.lease(cost=(0.0, 6.0))
    try:
        slot = next(slot for slot in pool._slots if slot.deps is lease.deps)
        expected = TokenPool._resource_interval(6.0, _Budget(5000, 3600.0), wall_now=0.0)
        assert slot.next_dispatch_at - clock.value == pytest.approx(expected)
        assert expected == pytest.approx(6.0 / (4600.0 / 3600.0))
    finally:
        lease.release()
        pool.close()


def test_search_policy_allows_ten_in_flight_per_token():
    pool = _pool(search_policy(10))
    leases = [pool.lease(cost=(0.0, 1.0)) for _ in range(41 - 1)]
    try:
        assert pool.worker_limit == 40
        counts: dict[str, int] = {}
        for lease in leases:
            counts[lease.deps.token_fp] = counts.get(lease.deps.token_fp, 0) + 1
        assert counts == {f"fingerprint-{index}": 10 for index in range(4)}
    finally:
        for lease in leases:
            lease.release()
        pool.close()


def test_rate_limit_only_ignores_plain_403():
    pool = _pool(search_policy(10))
    before = pool._slots[1].active_limit
    response = httpx.Response(403, json={"message": "Repository access blocked"}, request=GRAPHQL)
    try:
        pool.observe("fingerprint-1", response, "request")
        slot = pool._slots[1]
        assert slot.secondary_hits == 0
        assert slot.cooldown_until == 0.0
        assert slot.active_limit == before
        assert pool._global_cooldown_until == 0.0
    finally:
        pool.close()


@pytest.mark.parametrize(
    ("headers", "body"),
    [
        ({"retry-after": "30"}, {"message": "slow down"}),
        ({"x-ratelimit-remaining": "0"}, {"message": "API rate limit exceeded"}),
        ({}, {"message": "You have exceeded a secondary rate limit"}),
    ],
)
def test_rate_limit_only_counts_signalled_403(headers, body):
    pool = _pool(search_policy(10))
    response = httpx.Response(403, headers=headers, json=body, request=GRAPHQL)
    try:
        pool.observe("fingerprint-1", response, "request")
        slot = pool._slots[1]
        assert slot.secondary_hits == 1
        assert slot.cooldown_until > 0.0
        assert slot.active_limit == 1
    finally:
        pool.close()


def test_any_403_policy_keeps_counting_plain_403():
    pool = _pool(DETECTION_POLICY)
    response = httpx.Response(403, json={"message": "Repository access blocked"}, request=GRAPHQL)
    try:
        pool.observe("fingerprint-1", response, "request")
        assert pool._slots[1].secondary_hits == 1
    finally:
        pool.close()


def test_401_disables_one_slot_and_others_keep_serving():
    pool = _pool(search_policy(10))
    revoked = httpx.Response(401, request=GRAPHQL)
    try:
        pool.observe("fingerprint-0", revoked, "request")
        leases = [pool.lease(cost=(0.0, 1.0)) for _ in range(6)]
        assert "fingerprint-0" not in {lease.deps.token_fp for lease in leases}
        for lease in leases:
            lease.release()
    finally:
        pool.close()


def test_single_credential_yields_same_deps_and_ignores_observe():
    deps = _deps(0)
    source = SingleCredential(deps)
    assert isinstance(source, CredentialSource)
    try:
        with source.lease(cost=(0.0, 1.0)) as first, source.lease(cost=(1.0, 0.0)) as second:
            assert first is deps and second is deps
        source.observe("fingerprint-0", httpx.Response(403, request=GRAPHQL), "request")
    finally:
        source.close()
