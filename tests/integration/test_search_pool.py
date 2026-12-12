"""Searches on the four-token pool (`serve.search_credentials`, `serve.runner`)."""

from __future__ import annotations

import fakeredis
import httpx
import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.engine import Engine

from discover.pipeline import Deps
from lib.gh_client import token_fingerprint
from lib.token_pool import TokenPool, TokenPoolConfigurationError, search_policy
from limiter.buckets import BucketLimiter
from serve.runner import RunnerConfig, run_filter
from serve.search_credentials import build_search_deps
from store.settings import RunSettings
from tests.integration.test_runner import (
    count_response,
    graphql_batch_response,
    is_count,
    is_search_request,
    page_response,
    path_of,
    query_of,
    repo_item,
    spec_for,
)

PAGE = [repo_item(1, stars=10), repo_item(2, stars=100), repo_item(3, stars=50)]


@pytest.fixture(scope="module", autouse=True)
def schema(alembic_config):
    command.upgrade(alembic_config, "head")


@pytest.fixture()
def clean(clean_db):
    return clean_db()


def _handler(request: httpx.Request) -> httpx.Response:
    if path_of(request) == "/user":
        token = request.headers["Authorization"].removeprefix("Bearer ")
        return httpx.Response(200, json={"login": f"login-{token}"})
    if is_search_request(request):
        if is_count(request):
            return count_response(request, 3 if "created:" not in query_of(request) else 3)
        return page_response(PAGE)
    if path_of(request) == "/graphql" and "viewer" in request.content.decode():
        return httpx.Response(200, json={"data": {"viewer": {"login": "x"}, "rateLimit": {}}})
    if path_of(request) == "/graphql":
        return graphql_batch_response(request, {item["full_name"]: item for item in PAGE})
    return httpx.Response(404)


def _client(token: str) -> httpx.Client:
    return httpx.Client(
        headers={"Authorization": f"Bearer {token}"}, transport=httpx.MockTransport(_handler)
    )


def _pooled_deps(engine: Engine) -> tuple[Deps, TokenPool]:
    redis = fakeredis.FakeRedis()
    limiter = BucketLimiter(redis, max_concurrent=10)
    members = [
        Deps(
            client=_client(f"t{index}"),
            engine=engine,
            redis=redis,
            limiter=limiter,
            token_fp=token_fingerprint(f"t{index}"),
        )
        for index in range(4)
    ]
    pool = TokenPool(members, search_policy(10))
    return Deps(client=pool, engine=engine, redis=redis, limiter=limiter, token_fp="pool4"), pool


def _single_deps(engine: Engine) -> Deps:
    redis = fakeredis.FakeRedis()
    return Deps(
        client=_client("t0"),
        engine=engine,
        redis=redis,
        limiter=BucketLimiter(redis),
        token_fp=token_fingerprint("t0"),
    )


def test_pooled_search_spreads_requests_and_keeps_results(clean: Engine):
    single = run_filter(_single_deps(clean), spec_for(q="topic:ai"), config=RunnerConfig())
    deps, pool = _pooled_deps(clean)
    with clean.begin() as connection:
        connection.execute(text("DELETE FROM audit_log"))
    try:
        pooled = run_filter(deps, spec_for(q="topic:ai"), config=RunnerConfig(pool=pool))
    finally:
        pool.close()
    assert [item.repo_id for item in pooled.items] == [item.repo_id for item in single.items]
    with clean.connect() as connection:
        senders = set(connection.scalars(text("SELECT DISTINCT token_fp FROM audit_log")))
    assert senders <= set(pool.fingerprints) and len(senders) >= 2
    summary = pooled.result_summary["token_pool"]
    assert summary["mode"] == "pool4"
    assert len(summary["accounts"]) == 4
    assert single.result_summary["token_pool"] == {"mode": "single"}


def test_pooled_hydration_concurrency_is_worker_limit(clean: Engine, monkeypatch):
    import serve.runner as runner

    seen = {}
    real = runner.refresh_repos_batched

    def spy(*args, **kwargs):
        seen["concurrency"] = kwargs.get("concurrency")
        seen["adaptive"] = kwargs.get("adaptive")
        return real(*args, **kwargs)

    monkeypatch.setattr(runner, "refresh_repos_batched", spy)
    deps, pool = _pooled_deps(clean)
    try:
        run_filter(deps, spec_for(q="topic:ai"), config=RunnerConfig(pool=pool, adaptive=True))
    finally:
        pool.close()
    assert seen == {"concurrency": 40, "adaptive": None}


def test_build_search_deps_single_matches_today(clean: Engine):
    deps, pool = build_search_deps(
        clean, RunSettings(api_token_mode="single"), tokens=["t0"], client_factory=_client
    )
    try:
        assert pool is None
        assert deps.token_fp == token_fingerprint("t0")
        assert isinstance(deps.client, httpx.Client)
    finally:
        deps.client.close()


@pytest.mark.parametrize("count", [1, 2, 3])
def test_build_search_deps_pool_requires_four_tokens(clean: Engine, count):
    with pytest.raises(ValueError, match="exactly four configured GitHub tokens"):
        build_search_deps(
            clean,
            RunSettings(api_token_mode="pool4"),
            tokens=[f"t{index}" for index in range(count)],
            client_factory=_client,
        )


def test_pool_preflight_duplicate_account_fails_before_search(clean: Engine):
    sent: list[str] = []

    def same_login(token: str) -> httpx.Client:
        def handler(request):
            sent.append(path_of(request))
            return (
                _handler(request)
                if path_of(request) != "/user"
                else httpx.Response(200, json={"login": "same"})
            )

        return httpx.Client(
            headers={"Authorization": f"Bearer {token}"}, transport=httpx.MockTransport(handler)
        )

    with pytest.raises(TokenPoolConfigurationError, match="four distinct accounts"):
        build_search_deps(
            clean,
            RunSettings(api_token_mode="pool4"),
            tokens=[f"t{index}" for index in range(4)],
            client_factory=same_login,
        )
    assert "/search/repositories" not in sent


def test_live_pool_stats_are_written_while_running(clean: Engine):
    import json as _json

    from serve.executor import create_run
    from serve.search_credentials import start_pool_stats_writer

    run_id = create_run(
        clean, {"gitcorpus_filter": 1, "q": "language:go"}, api_version="2022-11-28"
    )
    with clean.begin() as connection:
        connection.execute(
            text("UPDATE runs SET status = 'running' WHERE id = :id"), {"id": run_id}
        )
    _deps, pool = _pooled_deps(clean)
    stop = start_pool_stats_writer(clean, run_id, pool, interval=0.05)
    try:
        import time as _time

        _time.sleep(0.3)
    finally:
        stop()
        pool.close()
    with clean.connect() as connection:
        stored = connection.scalar(
            text("SELECT result_summary FROM runs WHERE id = :id"), {"id": run_id}
        )
    stored = stored if isinstance(stored, dict) else _json.loads(stored)
    assert stored["token_pool"]["mode"] == "pool4"
    assert len(stored["token_pool"]["accounts"]) == 4
