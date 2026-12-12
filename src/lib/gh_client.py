import hashlib
import os
import time
from collections.abc import Callable, Mapping
from urllib.parse import urljoin, urlparse

import httpx

from lib import cancellation
from lib.credentials import CredentialSource, TokenPoolRetryExhausted
from limiter import secondary
from limiter.buckets import BucketLimiter
from limiter.classifier import Action, classify, classify_transport

API_BASE = "https://api.github.com"
API_VERSION = "2022-11-28"
USER_AGENT = "gitcorpus/0.0.1"
ACCEPT = "application/vnd.github+json"


def is_api_host(url: str) -> bool:
    parsed = urlparse(url)
    base = urlparse(API_BASE)
    return parsed.scheme == "https" and parsed.netloc == base.netloc


def load_tokens() -> list[str]:
    raw = os.environ.get("GITHUB_TOKENS", "")
    tokens = [token.strip() for token in raw.split(",") if token.strip()]
    if tokens:
        return tokens
    single = os.environ.get("GITHUB_TOKEN", "").strip()
    if single:
        return [single]
    return []


def token_source() -> str:
    """Name of the variable supplying credentials, for operator diagnostics."""
    if os.environ.get("GITHUB_TOKENS", "").strip():
        return "GITHUB_TOKENS"
    if os.environ.get("GITHUB_TOKEN", "").strip():
        return "GITHUB_TOKEN"
    return ""


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:12]


def build_headers(token: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": ACCEPT,
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


CLIENT_POOL_LIMITS = httpx.Limits(
    max_connections=64,
    max_keepalive_connections=64,
    keepalive_expiry=60.0,
)


def create_client(token: str | None = None, *, timeout: float = 30.0) -> httpx.Client:
    return httpx.Client(
        headers=build_headers(token),
        timeout=timeout,
        limits=CLIENT_POOL_LIMITS,
        trust_env=False,
    )


_TRIAGE_STATUSES = frozenset({403, 429, 422, 500, 502, 503, 504})
_TIMEOUT_STATUSES = frozenset({502, 504})
_RETRYABLE_ACTIONS = frozenset({Action.RETRY_AFTER, Action.WAIT_RESET, Action.BACKOFF})
_BODY_FALLBACK_CHARS = 300
_CANCEL_SLEEP_CHUNK = 1.0
_SECONDARY_PAUSE_CAP = 480.0
_CONNECT_RETRIES = 8
_CONNECT_BACKOFF_BASE = 5.0
_CONNECT_BACKOFF_CAP = 60.0
_SECONDARY_PAUSE_JITTER = 30.0
_DENIAL_JITTER = 1.0
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_SAME_HOST_REDIRECTS = 3
_REDIRECT_SCOPED_HEADERS = frozenset({"if-none-match", "if-modified-since"})


def _sleep_with_cancellation(seconds: float, sleep: Callable[[float], None]) -> None:
    """Sleep in short slices while a run is cancellable so Stop stays responsive."""
    if cancellation.bound() is None:
        sleep(seconds)
        return
    remaining = max(0.0, seconds)
    while True:
        cancellation.check()
        if remaining <= 0:
            return
        step = min(remaining, _CANCEL_SLEEP_CHUNK)
        sleep(step)
        remaining -= step


def resource_for_url(url: str) -> str:
    path = urlparse(url).path
    if path == "/search/repositories":
        return "search"
    if path == "/search/code":
        return "code_search"
    if path == "/graphql":
        return "graphql"
    return "core"


class ThrottledError(Exception):
    def __init__(self, retry_after: float) -> None:
        super().__init__(f"local limiter denied the request; retry after {retry_after}s")
        self.retry_after = retry_after


class PartialResultsError(Exception):
    def __init__(self, response: httpx.Response) -> None:
        request_url = str(response.request.url) if response.request is not None else ""
        super().__init__(
            f"GitHub returned SAML SSO partial results for {request_url} "
            f"(status {response.status_code})"
        )
        self.status_code = response.status_code
        self.url = request_url


class RequestFailed(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


def short_message(response: httpx.Response) -> str:
    payload = None
    try:
        payload = response.json()
    except Exception:
        payload = None
    if isinstance(payload, dict) and isinstance(payload.get("message"), str):
        return payload["message"]
    return response.text[:_BODY_FALLBACK_CHARS]


def next_link(header: str | None) -> str | None:
    if not header:
        return None
    for part in header.split(","):
        segments = part.split(";")
        url_part = segments[0].strip()
        if not (url_part.startswith("<") and url_part.endswith(">")):
            continue
        for segment in segments[1:]:
            key, _, value = segment.partition("=")
            if key.strip().lower() == "rel" and value.strip().strip('"').lower() == "next":
                return url_part[1:-1]
    return None


def _sso_partial_results(headers: httpx.Headers) -> bool:
    value = headers.get("x-github-sso")
    return value is not None and "partial-results" in str(value).lower()


def _error_fields(response: httpx.Response) -> tuple[str | None, str]:
    payload = None
    try:
        payload = response.json()
    except Exception:
        payload = None
    error_code: str | None = None
    message = ""
    if isinstance(payload, dict):
        errors = payload.get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            code = errors[0].get("code")
            if code is not None:
                error_code = str(code)
        raw_message = payload.get("message")
        if isinstance(raw_message, str):
            message = raw_message
    if not message:
        message = response.content[:_BODY_FALLBACK_CHARS].decode("utf-8", errors="replace")
    return error_code, message


def request_with_retry(
    client: httpx.Client | CredentialSource,
    method: str,
    url: str,
    *,
    json_body: dict | None = None,
    extra_headers: Mapping[str, str] | None = None,
    auth: bool = True,
    limiter: BucketLimiter | None = None,
    token_id: str | None = None,
    max_attempts: int = 5,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
    jitter: Callable[[], float] | None = None,
    on_response: Callable[[httpx.Response, float], None] | None = None,
    retry_5xx: bool = True,
) -> httpx.Response:
    if auth and not is_api_host(url):
        raise ValueError(f"refusing to send credentials to non-GitHub host: {url}")
    request_kwargs: dict = {}
    if json_body is not None:
        request_kwargs["json"] = json_body
    if extra_headers is not None:
        request_kwargs["headers"] = dict(extra_headers)
    # A CredentialSource (the token pool) lends a token per attempt; a plain
    # client is one fixed token, as before.
    pooled = isinstance(client, CredentialSource)
    if limiter is not None and token_id is None and not pooled:
        raise ValueError("token_id is required when a limiter is configured")
    limiter_key = token_id or ""
    refused: set[str] = set()
    connect_failures = 0
    denials = 0
    attempt = 0
    redirects = 0
    current_url = url
    while True:
        resource = resource_for_url(current_url)
        lease = None
        active_client = client
        if pooled:
            lease, active_client, limiter_key = _lease(client, resource, refused)
        if limiter is not None:
            acquired = limiter.acquire(resource, limiter_key, now=now())
            if not acquired.allowed:
                _release(lease)
                denials += 1
                if denials >= max_attempts:
                    raise ThrottledError(acquired.retry_after or 0.0)
                wait = (acquired.retry_after or 0.0) + (
                    jitter() * _DENIAL_JITTER if jitter is not None else 0.0
                )
                if limiter.deadline is not None:
                    limiter.deadline.bound_wait(wait)
                _sleep_with_cancellation(wait, sleep)
                continue
            denials = 0
        try:
            started = now()
            try:
                if auth:
                    response = active_client.request(method, current_url, **request_kwargs)
                else:
                    request = active_client.build_request(method, current_url, **request_kwargs)
                    request.headers.pop("Authorization", None)
                    response = active_client.send(request)
            finally:
                if limiter is not None:
                    limiter.release(resource, limiter_key)
                _release(lease)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # The connection never opened, so nothing reached GitHub and a retry
            # cannot duplicate anything. Wait out a network drop for a few minutes
            # instead of failing a long run on a blip.
            if max_attempts <= 1 or connect_failures >= _CONNECT_RETRIES:
                raise
            wait = min(_CONNECT_BACKOFF_CAP, _CONNECT_BACKOFF_BASE * 2**connect_failures)
            if jitter is not None:
                wait += jitter()
            connect_failures += 1
            if limiter is not None and limiter.deadline is not None:
                limiter.deadline.bound_wait(wait)
            _sleep_with_cancellation(wait, sleep)
            continue
        except httpx.TransportError:
            extra = {} if jitter is None else {"jitter": jitter}
            decision = classify_transport(attempt, **extra)
            if decision.action is Action.FAIL_LOUD or attempt + 1 >= max_attempts:
                raise
            attempt += 1
            wait = decision.sleep_seconds or 0.0
            if limiter is not None and limiter.deadline is not None:
                limiter.deadline.bound_wait(wait)
            _sleep_with_cancellation(wait, sleep)
            continue
        latency_ms = (now() - started) * 1000.0
        if on_response is not None:
            on_response(response, latency_ms)
        if pooled:
            client.observe(limiter_key, response, "request")
        if limiter is not None:
            limiter.update_from_headers(resource, limiter_key, response.headers, now=now())
        if method.upper() in {"GET", "HEAD"} and response.status_code in _REDIRECT_STATUSES:
            location = response.headers.get("location")
            if not location:
                return response
            if redirects >= _MAX_SAME_HOST_REDIRECTS:
                raise RequestFailed(response.status_code, "too many GitHub API redirects")
            redirected_url = urljoin(str(response.request.url), location)
            if auth and not is_api_host(redirected_url):
                raise RequestFailed(
                    response.status_code,
                    "refusing to send credentials across a non-GitHub API redirect",
                )
            headers = request_kwargs.get("headers")
            if isinstance(headers, Mapping):
                # Validators belong to the original resource. A rename redirect
                # targets a different URL whose representation has a different
                # ETag/Last-Modified contract.
                request_kwargs["headers"] = {
                    key: value
                    for key, value in headers.items()
                    if str(key).casefold() not in _REDIRECT_SCOPED_HEADERS
                }
            current_url = redirected_url
            redirects += 1
            continue
        if not retry_5xx and response.status_code in _TIMEOUT_STATUSES:
            return response
        if _sso_partial_results(response.headers):
            raise PartialResultsError(response)
        if response.status_code not in _TRIAGE_STATUSES:
            if response.status_code < 400:
                secondary.success(now())
            return response
        error_code, message = _error_fields(response)
        extra = {} if jitter is None else {"jitter": jitter}
        decision = classify(
            response.status_code,
            response.headers,
            attempt=attempt,
            error_code=error_code,
            message=message,
            now=now(),
            **extra,
        )
        if decision.action in _RETRYABLE_ACTIONS:
            attempt += 1
            if attempt >= max_attempts:
                return response
            wait = decision.sleep_seconds or 0.0
            if pooled and _is_rate_limited(response.status_code, decision.reason, message):
                # The pool has cooled this token down; the next attempt leases
                # another one and the pool does any waiting.
                refused.add(limiter_key)
                continue
            if response.status_code in (403, 429):
                streak = secondary.hit(now())
                wait = min(_SECONDARY_PAUSE_CAP, wait * 2 ** (streak - 1)) + (
                    jitter() * _SECONDARY_PAUSE_JITTER if jitter is not None else 0.0
                )
                if limiter is not None:
                    limiter.pause_at_least(resource, limiter_key, wait, now=now())
            if limiter is not None and limiter.deadline is not None:
                limiter.deadline.bound_wait(wait)
            _sleep_with_cancellation(wait, sleep)
            continue
        return response


def _lease(source: CredentialSource, resource: str, refused: set[str]):
    cost = (0.0, 1.0) if resource == "graphql" else (1.0, 0.0)
    try:
        lease = source.lease(cost=cost, exclude=frozenset(refused))
    except TokenPoolRetryExhausted:
        # Every token has refused this request: wait on the pool for any of them.
        refused.clear()
        lease = source.lease(cost=cost)
    deps = lease.__enter__()
    return lease, deps.client, deps.token_fp


def _release(lease) -> None:
    if lease is not None:
        lease.__exit__(None, None, None)


def _is_rate_limited(status: int, reason: str, message: str | None) -> bool:
    if status == 429 or reason in ("retry-after", "rate limit reset"):
        return True
    return status == 403 and "rate limit" in (message or "").casefold()
