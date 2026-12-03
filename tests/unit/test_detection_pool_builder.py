"""Building the four-account API detection pool (`serve.detect`).

Run #166 ran on exactly this path: four tokens, one shared Redis limiter at
three concurrent requests per identity, one audit buffer, and a cost profile
of 3 core calls and 6 GraphQL points per repo.
"""

from __future__ import annotations

import fakeredis
import httpx
import pytest

from detect.token_pool import TokenPoolConfigurationError
from lib.gh_client import token_fingerprint
from serve import detect as detect_module

API_CHANNELS = frozenset({"file", "author", "commit_trailer", "pr_metadata", "issue"})
TOKENS = ["token-a", "token-b", "token-c", "token-d"]


@pytest.fixture(autouse=True)
def _fake_redis(monkeypatch):
    monkeypatch.setattr("serve.runner._redis_or_fake", lambda: fakeredis.FakeRedis())


def test_four_tokens_build_one_pool_capped_at_three_per_identity():
    pool = detect_module._build_detection_token_pool(
        object(), TOKENS, API_CHANNELS, max_concurrent=18
    )
    try:
        assert pool.worker_limit == 12  # 4 identities x min(18, 3)
        stats = pool.stats()
        assert stats["profile"] == {"core": 3.0, "graphql": 6.0}
        assert [account["fingerprint"] for account in stats["accounts"]] == [
            token_fingerprint(token) for token in TOKENS
        ]
        limiters = {id(slot.deps.limiter) for slot in pool._slots}
        assert len(limiters) == 1  # one shared limiter
        buffers = {id(slot.deps.audit_buffer) for slot in pool._slots}
        assert len(buffers) == 1  # one shared audit buffer
    finally:
        pool.close()


def test_a_lower_setting_lowers_every_identity_and_file_cost_is_passed_through():
    pool = detect_module._build_detection_token_pool(
        object(), TOKENS, API_CHANNELS, max_concurrent=2, file_core_calls=8.5
    )
    try:
        assert pool.worker_limit == 8
        assert pool.stats()["profile"]["core"] == 8.5
    finally:
        pool.close()


def test_any_count_other_than_four_is_refused_before_clients_are_built(monkeypatch):
    built: list[str] = []
    monkeypatch.setattr(detect_module, "create_client", lambda token: built.append(token))
    with pytest.raises(ValueError, match="exactly 4"):
        detect_module._build_detection_token_pool(
            object(), TOKENS[:3], API_CHANNELS, max_concurrent=3
        )
    assert built == []


def test_a_rejected_pool_closes_every_client_it_opened(monkeypatch):
    opened: list[httpx.Client] = []

    def recording_client(token: str) -> httpx.Client:
        client = httpx.Client()
        opened.append(client)
        return client

    monkeypatch.setattr(detect_module, "create_client", recording_client)
    with pytest.raises(TokenPoolConfigurationError, match="distinct"):
        detect_module._build_detection_token_pool(
            object(), ["same", "same", "other", "fourth"], API_CHANNELS, max_concurrent=3
        )
    assert len(opened) == 4
    assert all(client.is_closed for client in opened)


def test_no_redis_means_no_limiter(monkeypatch):
    monkeypatch.setattr("serve.runner._redis_or_fake", lambda: None)
    pool = detect_module._build_detection_token_pool(
        object(), TOKENS, API_CHANNELS, max_concurrent=3
    )
    try:
        assert all(slot.deps.limiter is None for slot in pool._slots)
    finally:
        pool.close()
