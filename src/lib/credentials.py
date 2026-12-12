"""Where a GitHub request gets its token.

`lib.gh_client.request_with_retry` accepts either an ``httpx.Client`` (one fixed
token, today's behaviour) or a `CredentialSource`, from which it leases a token
for every attempt. This module has no imports from the request layer, so the
request layer can depend on it without a cycle.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import httpx

if TYPE_CHECKING:
    from discover.pipeline import Deps


class TokenPoolConfigurationError(ValueError):
    pass


class TokenPoolExhausted(RuntimeError):
    """No configured identity can safely serve another request."""


class TokenPoolRetryExhausted(RuntimeError):
    """A unit of work has already tried every currently usable identity."""


# (core points, graphql points) one request is expected to spend.
Cost = tuple[float, float]


@runtime_checkable
class CredentialSource(Protocol):
    def lease(
        self, *, cost: Cost, exclude: frozenset[str] = frozenset()
    ) -> AbstractContextManager[Deps]: ...

    def observe(self, token_fp: str, response: httpx.Response, phase: str) -> None: ...

    def close(self) -> None: ...


class SingleCredential:
    """One fixed token: every lease returns the same `Deps`."""

    def __init__(self, deps: Deps) -> None:
        self.deps = deps

    @contextmanager
    def _same(self) -> Iterator[Deps]:
        yield self.deps

    def lease(self, *, cost: Cost, exclude: frozenset[str] = frozenset()):
        return self._same()

    def observe(self, token_fp: str, response: httpx.Response, phase: str) -> None:
        return None

    def close(self) -> None:
        self.deps.client.close()
