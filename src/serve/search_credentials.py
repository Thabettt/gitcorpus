"""The credentials a search runs on, from the shared `api_token_mode` setting."""

from __future__ import annotations

import threading
from collections.abc import Callable

import httpx
from sqlalchemy.engine import Engine

from detect.token_pool import TOKEN_MODE_POOL4, token_mode_error
from discover.pipeline import Deps
from lib import audit
from lib.gh_client import create_client, load_tokens, token_fingerprint
from lib.token_pool import TokenPool, search_policy
from limiter.buckets import BucketLimiter
from serve.runner import _redis_or_fake, build_deps
from store.settings import RunSettings


def build_search_deps(
    engine: Engine,
    settings: RunSettings,
    *,
    tokens: list[str] | None = None,
    client_factory: Callable[[str], httpx.Client] = create_client,
) -> tuple[Deps, TokenPool | None]:
    """`single`: today's one-token `Deps`. `pool4`: a preflighted four-token pool
    handed to the request layer as `Deps.client`; a failed preflight raises, with
    no fallback to one token."""
    available = load_tokens() if tokens is None else tokens
    if settings.api_token_mode != TOKEN_MODE_POOL4:
        if not available:
            raise ValueError("no GitHub token configured; set GITHUB_TOKEN or GITHUB_TOKENS")
        token = available[0]
        deps = build_deps(
            engine,
            token=token,
            client=client_factory(token),
            max_concurrent=settings.limiter_max_concurrent,
        )
        return deps, None
    error = token_mode_error(TOKEN_MODE_POOL4, len(available))
    if error is not None:
        raise ValueError(error)
    per_token = settings.limiter_max_concurrent
    redis = _redis_or_fake()
    limiter = BucketLimiter(redis, max_concurrent=per_token) if redis is not None else None
    buffer = audit.AuditBuffer(engine)
    members = [
        Deps(
            client=client_factory(token),
            engine=engine,
            redis=redis,
            limiter=limiter,
            token_fp=token_fingerprint(token),
            audit_buffer=buffer,
        )
        for token in available
    ]
    pool = TokenPool(members, search_policy(per_token))
    try:
        pool.preflight()
    except Exception:
        pool.close()
        raise
    deps = Deps(
        client=pool,
        engine=engine,
        redis=redis,
        limiter=limiter,
        token_fp="pool4",
        audit_buffer=buffer,
    )
    return deps, pool


def start_pool_stats_writer(
    engine: Engine, run_id: int, pool: TokenPool, *, interval: float = 5.0
) -> Callable[[], None]:
    """Save the pool's per-token stats on the run every ``interval`` seconds while
    it is running, so the run page can show them live. Returns a stop function."""
    from serve.detect import _persist_detection_pool_stats

    stopped = threading.Event()

    def loop() -> None:
        while not stopped.wait(interval):
            try:
                _persist_detection_pool_stats(engine, run_id, {"mode": "pool4", **pool.stats()})
            except Exception:  # noqa: BLE001 - stats are best effort
                continue

    thread = threading.Thread(target=loop, name=f"search-pool-stats-{run_id}", daemon=True)
    thread.start()

    def stop() -> None:
        stopped.set()
        thread.join(timeout=interval + 1.0)

    return stop
