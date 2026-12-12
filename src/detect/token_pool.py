"""API detection's four-account pool: the general pool with detection's policy.

The machinery lives in `lib.token_pool`. Detection leases one token per
repository scan and prices the lease with `cost_profile`, spreads each token's
budget evenly until its reset, and runs two to three requests per token.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from discover.pipeline import Deps
from lib.token_pool import (
    DETECTION_POLICY,
    FIXED_API_TOKEN_COUNT,
    INITIAL_PER_TOKEN_CONCURRENCY,
    MAX_PER_TOKEN_CONCURRENCY,
    TOKEN_RESERVE,
    TokenLease,
    TokenPool,
    TokenPoolConfigurationError,
    TokenPoolExhausted,
    TokenPoolRetryExhausted,
    _Budget,
)

__all__ = [
    "FIXED_API_TOKEN_COUNT",
    "TOKEN_MODES",
    "TOKEN_MODE_POOL4",
    "TOKEN_MODE_SINGLE",
    "TOKEN_RESERVE",
    "DetectionCostProfile",
    "DetectionTokenPool",
    "TokenLease",
    "TokenPoolConfigurationError",
    "TokenPoolExhausted",
    "TokenPoolRetryExhausted",
    "_Budget",
    "cost_profile",
    "token_mode_error",
]

TOKEN_MODE_SINGLE = "single"
TOKEN_MODE_POOL4 = "pool4"
TOKEN_MODES = frozenset({TOKEN_MODE_SINGLE, TOKEN_MODE_POOL4})

_HISTORY_CHANNELS = frozenset({"author", "commit_trailer", "bot"})
_PR_CHANNELS = frozenset({"branch", "label", "pr_metadata"})


def token_mode_error(mode: str, configured_tokens: int) -> str | None:
    if mode == TOKEN_MODE_SINGLE:
        if configured_tokens < 1:
            return "Single-token API detection needs at least one configured GitHub token"
        return None
    if mode == TOKEN_MODE_POOL4:
        if configured_tokens != FIXED_API_TOKEN_COUNT:
            return (
                "Four-account API detection needs exactly four configured GitHub tokens; "
                f"found {configured_tokens}"
            )
        return None
    return f"Unknown API detection token mode {mode!r}"


@dataclass(frozen=True)
class DetectionCostProfile:
    core: float
    graphql: float


def cost_profile(channels: Sequence[str], *, file_core_calls: float = 3.0) -> DetectionCostProfile:
    """Per-repo budget cost used for pacing; `file_core_calls` comes from the
    pack schema and scan mode (see ``detect.estimate.file_rest_calls``)."""
    selected = frozenset(channels)
    core = file_core_calls if "file" in selected else 0.0
    graphql = 0.0
    if selected & _HISTORY_CHANNELS:
        graphql += 1.0
    if selected & _PR_CHANNELS:
        graphql += 3.0
    if "issue" in selected:
        graphql += 2.0
    return DetectionCostProfile(core=core, graphql=graphql)


class DetectionTokenPool(TokenPool):
    """Four-account API pool with per-identity pacing and a shared safety brake."""

    _label = "detection pool"
    _count_error = "API detection requires exactly {count} GitHub tokens"
    _distinct_error = "API detection tokens must be distinct"
    _retry_error = "no untried GitHub identity remains for this repository"

    def __init__(
        self,
        dependencies: Sequence[Deps],
        channels: Sequence[str],
        *,
        max_concurrency: int = MAX_PER_TOKEN_CONCURRENCY,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        file_core_calls: float = 3.0,
    ) -> None:
        per_token = max(1, min(int(max_concurrency), MAX_PER_TOKEN_CONCURRENCY))
        policy = replace(
            DETECTION_POLICY,
            initial_concurrency=min(INITIAL_PER_TOKEN_CONCURRENCY, per_token),
            max_concurrency=per_token,
        )
        super().__init__(dependencies, policy, clock=clock, wall_clock=wall_clock)
        self._profile = cost_profile(channels, file_core_calls=file_core_calls)

    def lease(  # type: ignore[override]
        self, *, exclude: frozenset[str] | None = None, cost=None
    ) -> TokenLease:
        price = cost if cost is not None else (self._profile.core, self._profile.graphql)
        return super().lease(cost=price, exclude=exclude or frozenset())

    def stats(self) -> dict[str, object]:
        stats = super().stats()
        stats["profile"] = {"core": self._profile.core, "graphql": self._profile.graphql}
        return stats
