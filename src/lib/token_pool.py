"""A fixed pool of four GitHub tokens with per-identity pacing.

Each request (or, for detection, each repository scan) leases the token that
has room and budget. A `PoolPolicy` sets how a run kind uses the pool:
concurrency per token, whether budget is spread evenly until the reset or spent
freely down to the reserve, and which 403 responses count as throttling.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

import httpx

from lib import audit, cancellation
from lib.credentials import Cost, CredentialSource, SingleCredential
from lib.gh_client import API_BASE, request_with_retry, resource_for_url

if TYPE_CHECKING:
    from discover.pipeline import Deps

__all__ = [
    "DETECTION_POLICY",
    "FIXED_API_TOKEN_COUNT",
    "TOKEN_RESERVE",
    "CredentialSource",
    "PoolPolicy",
    "SingleCredential",
    "TokenLease",
    "TokenPool",
    "TokenPoolConfigurationError",
    "TokenPoolExhausted",
    "TokenPoolRetryExhausted",
    "search_policy",
]

FIXED_API_TOKEN_COUNT = 4
TOKEN_RESERVE = 400
INITIAL_PER_TOKEN_CONCURRENCY = 2
MAX_PER_TOKEN_CONCURRENCY = 3
_SUCCESS_RAMP_RESPONSES = 40
_SECONDARY_DEFAULT_WAIT = 60.0
_LEASE_POLL_SECONDS = 0.25

_PREFLIGHT_QUERY = """
query {
  viewer { login }
  rateLimit { cost limit used remaining resetAt }
}
"""


class TokenPoolConfigurationError(ValueError):
    pass


class TokenPoolExhausted(RuntimeError):
    """No configured identity can safely serve another request."""


class TokenPoolRetryExhausted(RuntimeError):
    """A unit of work has already tried every currently usable identity."""


@dataclass(frozen=True)
class PoolPolicy:
    initial_concurrency: int
    max_concurrency: int
    pacing: Literal["even", "burst"]
    throttle_403: Literal["any", "rate_limit_only"]
    reserve: int = TOKEN_RESERVE
    ramp_after: int = _SUCCESS_RAMP_RESPONSES


DETECTION_POLICY = PoolPolicy(
    initial_concurrency=INITIAL_PER_TOKEN_CONCURRENCY,
    max_concurrency=MAX_PER_TOKEN_CONCURRENCY,
    pacing="even",
    throttle_403="any",
)


def search_policy(per_token: int) -> PoolPolicy:
    """Searches keep today's single-token concurrency on every token and spend
    budget freely down to the reserve: a search is minutes long, not hours."""
    width = max(1, int(per_token))
    return PoolPolicy(
        initial_concurrency=width,
        max_concurrency=width,
        pacing="burst",
        throttle_403="rate_limit_only",
    )


@dataclass
class _Budget:
    remaining: int | None = None
    reset_at: float | None = None


@dataclass
class _Slot:
    index: int
    deps: Deps
    max_concurrency: int
    active: int = 0
    active_limit: int = INITIAL_PER_TOKEN_CONCURRENCY
    next_dispatch_at: float = 0.0
    cooldown_until: float = 0.0
    success_streak: int = 0
    responses: int = 0
    secondary_hits: int = 0
    transient_hits: int = 0
    dispatches: int = 0
    disabled: bool = False
    core: _Budget = field(default_factory=_Budget)
    graphql: _Budget = field(default_factory=_Budget)

    def __post_init__(self) -> None:
        self.active_limit = min(self.active_limit, self.max_concurrency)


class TokenLease(AbstractContextManager["Deps"]):
    def __init__(self, owner: TokenPool, slot: _Slot) -> None:
        self._owner = owner
        self._slot = slot
        self._released = False

    @property
    def deps(self) -> Deps:
        return self._slot.deps

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._owner._release(self._slot)

    def __enter__(self) -> Deps:
        return self.deps

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.release()


class TokenPool:
    """Four-account API pool with per-identity pacing and a shared safety brake."""

    _label = "token pool"
    _count_error = "the token pool requires exactly {count} GitHub tokens"
    _distinct_error = "token pool tokens must be distinct"
    _retry_error = "no untried GitHub identity remains for this request"

    def __init__(
        self,
        dependencies: Sequence[Deps],
        policy: PoolPolicy,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        if len(dependencies) != FIXED_API_TOKEN_COUNT:
            raise TokenPoolConfigurationError(self._count_error.format(count=FIXED_API_TOKEN_COUNT))
        fingerprints = [deps.token_fp for deps in dependencies]
        if len(set(fingerprints)) != FIXED_API_TOKEN_COUNT:
            raise TokenPoolConfigurationError(self._distinct_error)
        self.policy = policy
        per_token = max(1, int(policy.max_concurrency))
        initial = max(1, min(int(policy.initial_concurrency), per_token))
        self._slots = [
            _Slot(index=index, deps=deps, max_concurrency=per_token, active_limit=initial)
            for index, deps in enumerate(dependencies)
        ]
        self._by_fingerprint = {slot.deps.token_fp: slot for slot in self._slots}
        self._clock = clock
        self._wall_clock = wall_clock
        self._condition = threading.Condition()
        self._global_cooldown_until = 0.0
        self._closed = False

    @property
    def primary(self) -> Deps:
        return self._slots[0].deps

    @property
    def worker_limit(self) -> int:
        return sum(slot.max_concurrency for slot in self._slots)

    @property
    def fingerprints(self) -> tuple[str, ...]:
        return tuple(slot.deps.token_fp for slot in self._slots)

    def preflight(self) -> None:
        identities: list[str] = []
        for slot in self._slots:
            identity_response = request_with_retry(
                slot.deps.client,
                "GET",
                f"{API_BASE}/user",
                limiter=slot.deps.limiter,
                token_id=slot.deps.token_fp,
                max_attempts=3,
                on_response=lambda response, _latency, fp=slot.deps.token_fp: self.observe(
                    fp, response, "preflight"
                ),
            )
            if identity_response.status_code != 200:
                raise TokenPoolConfigurationError(
                    f"GitHub token {slot.deps.token_fp} failed identity preflight "
                    f"(HTTP {identity_response.status_code})"
                )
            identity_payload = _json_object(identity_response)
            login = identity_payload.get("login")
            if not isinstance(login, str) or not login:
                raise TokenPoolConfigurationError(
                    f"GitHub token {slot.deps.token_fp} returned no account identity"
                )
            identities.append(login.casefold())
            graphql_response = request_with_retry(
                slot.deps.client,
                "POST",
                f"{API_BASE}/graphql",
                json_body={"query": _PREFLIGHT_QUERY},
                limiter=slot.deps.limiter,
                token_id=slot.deps.token_fp,
                max_attempts=3,
                on_response=lambda response, _latency, fp=slot.deps.token_fp: self.observe(
                    fp, response, "preflight"
                ),
            )
            if graphql_response.status_code != 200:
                raise TokenPoolConfigurationError(
                    f"GitHub token {slot.deps.token_fp} failed GraphQL preflight "
                    f"(HTTP {graphql_response.status_code})"
                )
            payload = _json_object(graphql_response)
            if payload.get("errors"):
                raise TokenPoolConfigurationError(
                    f"GitHub token {slot.deps.token_fp} returned GraphQL preflight errors"
                )
            self._observe_graphql_payload(slot, payload)

        if len(set(identities)) != FIXED_API_TOKEN_COUNT:
            raise TokenPoolConfigurationError(
                "the four GitHub tokens must belong to four distinct accounts"
            )

    def lease(self, *, cost: Cost, exclude: frozenset[str] = frozenset()) -> TokenLease:
        excluded = exclude or frozenset()
        while True:
            cancellation.check()
            with self._condition:
                if self._closed:
                    raise RuntimeError(f"{self._label} is closed")
                now = self._clock()
                wall_now = self._wall_clock()
                ready: list[_Slot] = []
                next_ready: list[float] = []
                for slot in self._slots:
                    if slot.disabled or slot.deps.token_fp in excluded:
                        continue
                    available_at = self._available_at(slot, now, wall_now, cost)
                    next_ready.append(available_at)
                    if slot.active < slot.active_limit and available_at <= now:
                        ready.append(slot)
                if ready:
                    slot = min(
                        ready,
                        key=lambda candidate: (
                            candidate.active / max(1, candidate.active_limit),
                            candidate.dispatches,
                            candidate.index,
                        ),
                    )
                    slot.active += 1
                    slot.dispatches += 1
                    interval = self._dispatch_interval(slot, wall_now, cost)
                    slot.next_dispatch_at = max(now, slot.next_dispatch_at) + interval
                    return TokenLease(self, slot)
                if not next_ready:
                    if any(not slot.disabled for slot in self._slots):
                        raise TokenPoolRetryExhausted(self._retry_error)
                    raise TokenPoolExhausted(
                        f"all GitHub identities in the {self._label} are disabled"
                    )
                future = min(next_ready)
                timeout = max(0.01, min(_LEASE_POLL_SECONDS, future - now))
                self._condition.wait(timeout=timeout)

    def observe(self, token_fp: str, response: httpx.Response, phase: str) -> None:
        slot = self._by_fingerprint.get(token_fp)
        if slot is None:
            return
        now = self._clock()
        with self._condition:
            slot.responses += 1
            resource = response.headers.get("x-ratelimit-resource")
            if not resource and response.request is not None:
                resource = resource_for_url(str(response.request.url))
            budget = slot.graphql if resource == "graphql" else slot.core
            remaining = _integer(response.headers.get("x-ratelimit-remaining"))
            reset_at = _number(response.headers.get("x-ratelimit-reset"))
            if remaining is not None:
                budget.remaining = remaining
            if reset_at is not None:
                budget.reset_at = reset_at
            payload = audit.cached_json(response)
            if payload is None:
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
            graphql_errors = False
            if resource == "graphql" and isinstance(payload, Mapping):
                self._observe_graphql_payload(slot, payload)
                graphql_errors = bool(payload.get("errors"))

            if response.status_code == 401:
                slot.disabled = True
                slot.success_streak = 0
                slot.active_limit = 1
            elif response.status_code in (403, 429) and self._is_throttle(response, payload):
                wait = _number(response.headers.get("retry-after")) or _SECONDARY_DEFAULT_WAIT
                slot.secondary_hits += 1
                slot.success_streak = 0
                slot.active_limit = 1
                slot.cooldown_until = max(slot.cooldown_until, now + wait + slot.index)
                self._global_cooldown_until = max(self._global_cooldown_until, now + wait)
            elif response.status_code in (500, 502, 503, 504):
                slot.transient_hits += 1
                slot.success_streak = 0
                slot.active_limit = max(1, slot.active_limit - 1)
            elif 200 <= response.status_code < 300 and phase != "preflight" and not graphql_errors:
                slot.success_streak += 1
                if (
                    slot.success_streak >= self.policy.ramp_after
                    and slot.active_limit < slot.max_concurrency
                ):
                    slot.active_limit += 1
                    slot.success_streak = 0
            self._condition.notify_all()

    def raise_if_exhausted(self) -> None:
        with self._condition:
            if all(slot.disabled for slot in self._slots):
                raise TokenPoolExhausted(f"all GitHub identities in the {self._label} are disabled")

    def stats(self) -> dict[str, object]:
        with self._condition:
            now = self._clock()
            return {
                "tokens": FIXED_API_TOKEN_COUNT,
                "reserve": self.policy.reserve,
                "global_cooldown_seconds": round(max(0.0, self._global_cooldown_until - now), 1),
                "accounts": [
                    {
                        "fingerprint": slot.deps.token_fp,
                        "dispatches": slot.dispatches,
                        "responses": slot.responses,
                        "secondary_hits": slot.secondary_hits,
                        "transient_hits": slot.transient_hits,
                        "active": slot.active,
                        "active_limit": slot.active_limit,
                        "disabled": slot.disabled,
                        "cooldown_seconds": round(max(0.0, slot.cooldown_until - now), 1),
                        "core_remaining": slot.core.remaining,
                        "graphql_remaining": slot.graphql.remaining,
                    }
                    for slot in self._slots
                ],
            }

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._condition.notify_all()
        seen: set[int] = set()
        for slot in self._slots:
            marker = id(slot.deps.client)
            if marker in seen:
                continue
            seen.add(marker)
            slot.deps.client.close()

    def _is_throttle(self, response: httpx.Response, payload: object) -> bool:
        if response.status_code == 429 or self.policy.throttle_403 == "any":
            return True
        if response.headers.get("retry-after") is not None:
            return True
        if response.headers.get("x-ratelimit-remaining") == "0":
            return True
        message = payload.get("message") if isinstance(payload, Mapping) else None
        return isinstance(message, str) and "rate limit" in message.casefold()

    def _release(self, slot: _Slot) -> None:
        with self._condition:
            slot.active = max(0, slot.active - 1)
            self._condition.notify_all()

    def _available_at(self, slot: _Slot, now: float, wall_now: float, cost: Cost) -> float:
        available = max(
            now,
            slot.next_dispatch_at,
            slot.cooldown_until,
            self._global_cooldown_until,
        )
        reserve = self.policy.reserve
        for points, budget in ((cost[0], slot.core), (cost[1], slot.graphql)):
            if points <= 0 or budget.remaining is None or budget.remaining > reserve + points:
                continue
            if budget.reset_at is None:
                return max(available, now + _SECONDARY_DEFAULT_WAIT)
            available = max(available, now + max(0.0, budget.reset_at - wall_now))
        return available

    def _dispatch_interval(self, slot: _Slot, wall_now: float, cost: Cost) -> float:
        if self.policy.pacing == "burst":
            return 0.0
        return max(
            self._resource_interval(cost[0], slot.core, wall_now, reserve=self.policy.reserve),
            self._resource_interval(cost[1], slot.graphql, wall_now, reserve=self.policy.reserve),
        )

    @staticmethod
    def _resource_interval(
        cost: float, budget: _Budget, wall_now: float, *, reserve: int = TOKEN_RESERVE
    ) -> float:
        if cost <= 0:
            return 0.0
        remaining = budget.remaining
        reset_at = budget.reset_at
        if remaining is not None and reset_at is not None and reset_at > wall_now:
            usable = max(1.0, float(remaining - reserve))
            rate = usable / max(1.0, reset_at - wall_now)
        else:
            rate = (5000.0 - reserve) / 3600.0
        return cost / max(rate, 0.001)

    def _observe_graphql_payload(self, slot: _Slot, payload: Mapping[str, Any]) -> None:
        data = payload.get("data")
        if not isinstance(data, Mapping):
            return
        node = data.get("rateLimit")
        if not isinstance(node, Mapping):
            return
        remaining = _integer(node.get("remaining"))
        if remaining is not None:
            slot.graphql.remaining = remaining
        reset = node.get("resetAt")
        if isinstance(reset, str):
            parsed = _instant(reset)
            if parsed is not None:
                slot.graphql.reset_at = parsed.timestamp()


def _integer(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _number(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _instant(value: str) -> datetime | None:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _json_object(response: httpx.Response) -> Mapping[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise TokenPoolConfigurationError("GitHub preflight returned malformed JSON") from exc
    if not isinstance(payload, Mapping):
        raise TokenPoolConfigurationError("GitHub preflight returned a non-object payload")
    return payload
