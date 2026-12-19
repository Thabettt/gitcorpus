from __future__ import annotations

import logging
import os
import random
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlparse

import httpx
from sqlalchemy import bindparam, select, update
from sqlalchemy.engine import Engine

from discover import pipeline
from discover.pipeline import Deps
from enrich.cost_planner import plan_enrichment
from enrich.geo_resolver import (
    GEO_RESOLVER_VERSION,
    GeoCache,
    _owner_cache_key,
    resolve_many,
)
from enrich.graphql_file_presence import FilePresenceAdapter
from enrich.graphql_owner_location import OwnerGeoProfile, OwnerGeoProfileAdapter
from enrich.segment_executor import execute_segments
from enrich.trees_first import fetch_tree
from hydrate.tail import RefreshStats, refresh_repos_batched
from lib import audit, cancellation, progress
from lib.batching import chunked
from lib.deadlines import Deadline, DeadlineExceededError, request_deadline_seconds
from lib.gh_client import (
    API_BASE,
    PartialResultsError,
    RequestFailed,
    ThrottledError,
    create_client,
    load_tokens,
    request_with_retry,
    token_fingerprint,
)
from lib.graphql_batch import fetch_batch
from lib.token_pool import TokenPool
from limiter.adaptive import (
    MAX_BATCH,
    MAX_WINDOW,
    MIN_WINDOW,
    AdaptiveConfig,
    AdaptiveController,
    adaptive_enabled,
)
from limiter.buckets import BucketLimiter
from scheduler.tiering import order_repos
from serve.executor import Runner, RunPayload, RunPayloadItem
from serve.filter_spec import FilterSpec, parse_filter_spec, spec_to_query
from serve.virtual_params import GEO_CONFIDENCE_ORDER
from store.models import Owner, Repo
from store.settings import RunSettings

_INT_PARAMS = ("page", "per_page", "since")
_R44_VIRTUALS = ("min_loc", "max_loc")
_DOCKERFILE_PATH = "Dockerfile"
_ID_BATCH = 5000
HYDRATION_CONCURRENCY_CEILING = 32

logger = logging.getLogger("gitcorpus.serve")


class RedisUnavailable(RuntimeError):
    pass


@dataclass
class RunnerConfig:
    max_shards: int = 10
    max_candidates: int = 500
    max_hydrate: int = 200
    max_enrich: int = 100
    request_deadline_seconds: float | None = None
    graphql_batch: bool = True
    graphql_batch_size: int = 29
    adaptive: bool = False
    concurrency: int = 1
    discovery_concurrency: int = 32
    # Set when the search runs on the four-token pool (`serve.search_credentials`).
    pool: TokenPool | None = None


def runner_config_from(settings: RunSettings) -> RunnerConfig:
    return RunnerConfig(
        max_shards=settings.max_shards,
        max_candidates=settings.max_candidates,
        max_hydrate=settings.max_hydrate,
        max_enrich=settings.max_enrich,
        request_deadline_seconds=float(settings.request_deadline_seconds),
        graphql_batch=settings.graphql_batch,
        graphql_batch_size=settings.graphql_batch_size,
        adaptive=settings.adaptive,
        concurrency=min(settings.limiter_max_concurrent, HYDRATION_CONCURRENCY_CEILING),
        discovery_concurrency=settings.discovery_concurrency,
    )


def _redis_or_fake():
    url = os.environ.get("REDIS_URL")
    if url:
        try:
            import redis as redis_module

            client = redis_module.Redis.from_url(url)
            client.ping()
            return client
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            if os.environ.get("GITCORPUS_REDIS_STRICT") == "1":
                raise RedisUnavailable(reason) from exc
            logger.warning(
                "REDIS_URL is set but unreachable (%s); falling back to fakeredis", reason
            )
    try:
        import fakeredis

        return fakeredis.FakeRedis()
    except ImportError:
        return None


def build_deps(
    engine: Engine,
    *,
    token: str | None = None,
    redis_client=None,
    client: httpx.Client | None = None,
    config: RunnerConfig | None = None,
    max_concurrent: int = 10,
) -> Deps:
    if token is None:
        tokens = load_tokens()
        if not tokens:
            raise ValueError("no GitHub token configured; set GITHUB_TOKEN or GITHUB_TOKENS")
        token = tokens[0]
    if redis_client is None:
        redis_client = _redis_or_fake()
    return Deps(
        client=client if client is not None else create_client(token),
        engine=engine,
        redis=redis_client,
        limiter=(
            BucketLimiter(redis_client, max_concurrent=max_concurrent)
            if redis_client is not None
            else None
        ),
        token_fp=token_fingerprint(token),
        audit_buffer=audit.AuditBuffer(engine),
    )


def _iso(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if not isinstance(value, datetime):
        return str(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _audit_hook(
    deps: Deps,
    *,
    run_id: int | None = None,
    phase: str | None = None,
    ledger: audit.PointsLedger | None = None,
) -> Callable[[httpx.Response, float], None]:
    def hook(response: httpx.Response, latency_ms: float) -> None:
        request = response.request
        params: dict[str, object] = {}
        if request is not None:
            params = dict(parse_qsl(urlparse(str(request.url)).query))
            for key in _INT_PARAMS:
                raw = params.get(key)
                if isinstance(raw, str) and raw.isdigit():
                    params[key] = int(raw)
        record = audit.record_from_response(
            params,
            response,
            token_fp=audit.sender_fingerprint(response, deps.token_fp),
            latency_ms=latency_ms,
            run_id=run_id,
            phase=phase,
        )
        if ledger is not None and phase is not None:
            ledger.add(phase, audit.cached_json(response))
        if deps.audit_buffer is not None:
            deps.audit_buffer.add(record)
        else:
            audit.record_audit(deps.engine, record)

    return hook


def _load_rows(
    engine: Engine, repo_ids: list[int], *, batch_size: int = _ID_BATCH
) -> dict[int, dict]:
    if not repo_ids:
        return {}
    result: dict[int, dict] = {}
    with engine.connect() as connection:
        for batch in chunked(repo_ids, batch_size):
            rows = connection.execute(
                select(
                    Repo.id,
                    Repo.full_name,
                    Repo.owner_id,
                    Repo.stargazers,
                    Repo.created_at.label("repo_created_at"),
                    Repo.forks_count,
                    Repo.pushed_at,
                    Repo.archived,
                    Repo.language,
                    Repo.license_spdx,
                    Repo.topics,
                    Repo.default_branch,
                    Repo.deleted_at,
                    Owner.login.label("owner_login"),
                    Owner.location_raw.label("owner_location_raw"),
                    Owner.country_iso.label("owner_country_iso"),
                    Owner.geo_confidence.label("owner_geo_confidence"),
                )
                .join(Owner, Owner.id == Repo.owner_id)
                .where(Repo.id.in_(batch))
            ).mappings()
            for row in rows:
                if row["deleted_at"] is not None:
                    continue
                view = dict(row)
                view["pushed_at"] = _iso(row["pushed_at"])
                view["country_iso"] = row["owner_country_iso"]
                view["geo_confidence"] = row["owner_geo_confidence"]
                result[row["id"]] = view
    return result


def _ordered_rows(engine: Engine, repo_ids: list[int]) -> list[dict]:
    return order_repos(list(_load_rows(engine, repo_ids).values()))


def _hydrate(
    deps: Deps,
    rows: list[dict],
    cfg: RunnerConfig,
    hook: Callable[[httpx.Response, float], None],
    on_progress: Callable[[int, int], None] | None = None,
    on_apply_progress: Callable[[int, int], None] | None = None,
) -> RefreshStats:
    candidates = rows[: cfg.max_hydrate]
    if not candidates:
        return RefreshStats()
    adaptive = None
    concurrency = cfg.concurrency
    if cfg.pool is not None:
        # The pool gates each token itself; the window controller would only
        # second-guess it.
        concurrency = cfg.pool.worker_limit
    elif cfg.adaptive or adaptive_enabled():
        ceiling = min(MAX_WINDOW, cfg.concurrency)
        if ceiling >= MIN_WINDOW:
            # The controller must share `refresh_repos_batched`'s clock: this call leaves
            # `now` at its default `time.time`, so the controller uses the same callable.
            adaptive = AdaptiveController(
                AdaptiveConfig(initial_window=min(20, ceiling), max_window=ceiling),
                now=time.time,
                initial_batch=min(cfg.graphql_batch_size, MAX_BATCH),
            )
    return refresh_repos_batched(
        deps.engine,
        deps.client,
        candidates,
        limiter=deps.limiter,
        token_id=deps.token_fp,
        on_response=hook,
        deadline=deps.limiter.deadline if deps.limiter is not None else None,
        batch_size=cfg.graphql_batch_size,
        allow_requests=cfg.graphql_batch,
        on_progress=on_progress,
        on_apply_progress=on_apply_progress,
        concurrency=concurrency,
        adaptive=adaptive,
        jitter=random.random,
    )


def _apply_db_filters(rows: list[dict], virtual: dict) -> list[dict]:
    min_stars = virtual.get("min_stars")
    team_topic = virtual.get("team_topic")
    kept: list[dict] = []
    for row in rows:
        if isinstance(min_stars, int) and (row["stargazers"] or 0) < min_stars:
            continue
        if isinstance(team_topic, str):
            topics = [topic.casefold() for topic in _topics(row)]
            if team_topic.casefold() not in topics:
                continue
        kept.append(row)
    return kept


def _topics(row: dict) -> list[str]:
    topics = row.get("topics")
    if isinstance(topics, list):
        return [topic for topic in topics if isinstance(topic, str)]
    return []


def _load_owners(engine: Engine, owner_ids: list[int]) -> dict[int, dict]:
    if not owner_ids:
        return {}
    result: dict[int, dict] = {}
    with engine.connect() as connection:
        for batch in chunked(owner_ids, _ID_BATCH):
            rows = connection.execute(
                select(
                    Owner.id,
                    Owner.login,
                    Owner.type,
                    Owner.location_raw,
                    Owner.country_iso,
                    Owner.geo_confidence,
                    Owner.geo_version,
                    Owner.blog,
                ).where(Owner.id.in_(batch))
            ).mappings()
            result.update({row["id"]: dict(row) for row in rows})
    return result


def _fetch_owner_profile(
    deps: Deps,
    login: str,
    hook: Callable[[httpx.Response, float], None],
) -> tuple[bool, OwnerGeoProfile | None]:
    try:
        response = request_with_retry(
            deps.client,
            "GET",
            f"{API_BASE}/users/{login}",
            limiter=deps.limiter,
            token_id=deps.token_fp,
            on_response=hook,
        )
    except (PartialResultsError, ThrottledError, httpx.HTTPError):
        return False, None
    if response.status_code != 200:
        return False, None
    try:
        payload = response.json()
    except ValueError:
        return False, None
    if not isinstance(payload, dict):
        return True, OwnerGeoProfile(None, None)
    location = payload.get("location")
    blog = payload.get("blog")
    return True, OwnerGeoProfile(
        location if isinstance(location, str) and location.strip() else None,
        blog if isinstance(blog, str) and blog.strip() else None,
    )


def _fetch_owner_location(
    deps: Deps,
    login: str,
    hook: Callable[[httpx.Response, float], None],
) -> tuple[bool, str | None]:
    """Compatibility wrapper for callers that only need the location."""
    ok, profile = _fetch_owner_profile(deps, login, hook)
    return ok, profile.location if profile is not None else None


def _fetch_language_bytes(
    deps: Deps,
    full_name: str,
    hook: Callable[[httpx.Response, float], None],
) -> tuple[bool, dict[str, object] | None]:
    try:
        response = request_with_retry(
            deps.client,
            "GET",
            f"{API_BASE}/repos/{full_name}/languages",
            limiter=deps.limiter,
            token_id=deps.token_fp,
            on_response=hook,
        )
    except (PartialResultsError, ThrottledError, DeadlineExceededError, httpx.HTTPError):
        return False, None
    if response.status_code != 200:
        return False, None
    try:
        payload = response.json()
    except ValueError:
        return False, None
    if not isinstance(payload, dict):
        return True, {}
    return True, payload


def _resolve_owner_geo(
    deps: Deps,
    rows: list[dict],
    *,
    fetch_missing: bool,
    budget: int,
    hook: Callable[[httpx.Response, float], None],
    report: dict,
    cfg: RunnerConfig,
) -> int:
    """Resolve owner country for every row and annotate it in place.

    Locations captured during discovery/hydration resolve locally at no request
    cost. When ``fetch_missing`` is true (a geo filter needs a country), owners
    with no stored location are fetched from GitHub within ``budget``.
    """
    owner_ids = list(dict.fromkeys(row["owner_id"] for row in rows))
    if not owner_ids:
        return 0
    owners = _load_owners(deps.engine, owner_ids)
    cache = GeoCache(deps.engine)
    pending_owners: list[tuple[int, str]] = []
    fetch_targets: list[tuple[int, str]] = []
    for owner_id in owner_ids:
        owner = owners.get(owner_id)
        if owner is None:
            continue
        if owner["geo_version"] == GEO_RESOLVER_VERSION and (
            owner["country_iso"] is not None or owner["geo_confidence"] == "unmatched"
        ):
            continue
        has_signal = owner["location_raw"] is not None or owner["blog"] is not None
        if not fetch_missing and not has_signal:
            # Leave owners we cannot resolve locally stale, so a later
            # country-filtered run can still fetch their profile.
            continue
        pending_owners.append((owner_id, owner["login"]))
        if fetch_missing and owner["location_raw"] is None:
            fetch_targets.append((owner_id, owner["login"]))
    lookups = fetch_targets[: max(0, budget)]
    if lookups:
        rows_by_login = {login: owner_id for owner_id, login in lookups}
        owner_types = {login: owners[owner_id]["type"] for owner_id, login in lookups}
        used = {"n": 0}
        used_lock = threading.Lock()
        answered: set[int] = set()

        def fallback(login: str) -> object | None:
            ok, profile = _fetch_owner_profile(deps, login, hook)
            if not ok or profile is None or profile.location is None:
                with used_lock:
                    used["n"] += 1
            if not ok:
                return None
            answered.add(rows_by_login[login])
            if profile is not None:
                owners[rows_by_login[login]]["location_raw"] = profile.location
                owners[rows_by_login[login]]["blog"] = profile.blog
            return profile

        outcome = fetch_batch(
            OwnerGeoProfileAdapter(owner_types, batch_size=cfg.graphql_batch_size),
            list(rows_by_login),
            client=deps.client,
            limiter=deps.limiter,
            token_id=deps.token_fp,
            fallback=fallback,
            on_response=hook,
            deadline=deps.limiter.deadline if deps.limiter is not None else None,
            allow_requests=cfg.graphql_batch,
            concurrency=cfg.concurrency,
            jitter=random.random,
        )
        report["owners"] = outcome.stats.as_dict()
        for login, owner_id in rows_by_login.items():
            if login not in outcome.values:
                continue
            used["n"] += 1
            answered.add(owner_id)
            profile = outcome.values[login]
            if not isinstance(profile, OwnerGeoProfile):
                continue
            owners[owner_id]["location_raw"] = profile.location
            owners[owner_id]["blog"] = profile.blog
        used_count = used["n"]
    else:
        used_count = 0
    pending = [
        (owner_id, owners[owner_id]["location_raw"], owners[owner_id]["blog"])
        for owner_id, _login in pending_owners
        if owners[owner_id]["location_raw"] is not None
        or owners[owner_id]["blog"] is not None
        or owner_id in (answered if lookups else set())
    ]
    resolved = resolve_many(
        deps.engine,
        [raw for _, raw, _blog in pending],
        blogs=[blog for _, _raw, blog in pending],
        cache=cache,
    )
    updates: list[dict] = []
    for owner_id, raw, blog in pending:
        result = resolved.get(_owner_cache_key(raw, blog, None))
        confidence = result.confidence if result is not None else "unmatched"
        country_iso = result.country_iso if result is not None else None
        updates.append(
            {
                "owner_id": owner_id,
                "location_raw": raw,
                "blog": blog,
                "country_iso": country_iso,
                "geo_confidence": confidence,
                "geo_version": GEO_RESOLVER_VERSION,
            }
        )
        owner = owners[owner_id]
        owner["country_iso"] = country_iso
        owner["geo_confidence"] = confidence
        owner["geo_version"] = GEO_RESOLVER_VERSION
    if updates:
        statement = (
            update(Owner)
            .where(Owner.id == bindparam("owner_id"))
            .values(
                location_raw=bindparam("location_raw"),
                blog=bindparam("blog"),
                country_iso=bindparam("country_iso"),
                geo_confidence=bindparam("geo_confidence"),
                geo_version=bindparam("geo_version"),
            )
        )
        with deps.engine.begin() as connection:
            connection.execute(statement, updates)
    for row in rows:
        owner = owners.get(row["owner_id"])
        if owner is None:
            continue
        row["country_iso"] = owner["country_iso"]
        row["geo_confidence"] = owner["geo_confidence"]
    return used_count


def _filter_geo(rows: list[dict], virtual: Mapping[str, object]) -> tuple[list[dict], int]:
    country = virtual.get("owner_country")
    threshold = virtual.get("min_geo_confidence")
    threshold_index = None
    if isinstance(threshold, str) and threshold in GEO_CONFIDENCE_ORDER:
        threshold_index = GEO_CONFIDENCE_ORDER.index(threshold)
    kept: list[dict] = []
    skipped = 0
    for row in rows:
        if country is not None and row.get("country_iso") is None:
            skipped += 1
            continue
        if country is not None and row["country_iso"] != country:
            continue
        if threshold_index is not None:
            confidence = row.get("geo_confidence")
            if confidence not in GEO_CONFIDENCE_ORDER:
                skipped += 1
                continue
            if GEO_CONFIDENCE_ORDER.index(confidence) > threshold_index:
                continue
        kept.append(row)
    return kept, skipped


def _apply_geo(
    deps: Deps,
    rows: list[dict],
    virtual: dict,
    budget: int,
    hook: Callable[[httpx.Response, float], None],
    report: dict,
    cfg: RunnerConfig,
) -> tuple[list[dict], int, int]:
    used = _resolve_owner_geo(
        deps,
        rows,
        fetch_missing=True,
        budget=budget,
        hook=hook,
        report=report,
        cfg=cfg,
    )
    kept, skipped = _filter_geo(rows, virtual)
    return kept, used, skipped


def _apply_dockerfile(
    deps: Deps,
    rows: list[dict],
    wanted: object,
    budget: int,
    hook: Callable[[httpx.Response, float], None],
    report: dict,
    cfg: RunnerConfig,
) -> tuple[list[dict], int, int]:
    if not isinstance(wanted, bool):
        return rows, 0, 0
    selected = rows[: max(0, budget)]
    leftover = [row for row in rows[max(0, budget) :]]
    if not selected:
        return [], len(leftover), 0

    def fallback(key: str) -> object | None:
        row = rows_by_key[key]
        try:
            presence = fetch_tree(
                deps.client,
                row["full_name"],
                ref=row["default_branch"] or None,
                limiter=deps.limiter,
                token_id=deps.token_fp,
                on_response=hook,
            )
        except (RequestFailed, ThrottledError, PartialResultsError):
            return None
        if presence.truncated and not presence.has(_DOCKERFILE_PATH):
            # A truncated tree cannot prove absence; treat it as unknown so the
            # repo is skipped-and-warned instead of silently filtered out.
            return None
        return presence.has(_DOCKERFILE_PATH)

    rows_by_key = {str(row["id"]): row for row in selected}
    outcome = fetch_batch(
        FilePresenceAdapter(
            _DOCKERFILE_PATH,
            {key: row["full_name"] for key, row in rows_by_key.items()},
            batch_size=cfg.graphql_batch_size,
        ),
        list(rows_by_key),
        client=deps.client,
        limiter=deps.limiter,
        token_id=deps.token_fp,
        fallback=fallback,
        on_response=hook,
        deadline=deps.limiter.deadline if deps.limiter is not None else None,
        allow_requests=cfg.graphql_batch,
        concurrency=cfg.concurrency,
        jitter=random.random,
    )
    report["files"] = outcome.stats.as_dict()
    kept: list[dict] = []
    skipped_count = len(leftover)
    used = 0
    for key, row in rows_by_key.items():
        value = outcome.values.get(key)
        if value is None:
            skipped_count += 1
            continue
        used += 1
        row["has_dockerfile"] = bool(value)
        if bool(value) == wanted:
            kept.append(row)
    return kept, skipped_count, used


def _record_handler(rows_by_id: dict[int, dict], field: str, virtual: dict):
    value = virtual[field]

    def handler(ids):
        kept = _apply_db_filters([rows_by_id[repo_id] for repo_id in ids], {field: value})
        return [row["id"] for row in kept], 0

    return handler


def _commit_handler(
    rows_by_id: dict[int, dict],
    virtual: dict,
    commit_counts: Mapping[str, int],
    skipped: dict,
):
    def handler(ids):
        kept = []
        for repo_id in ids:
            count = rows_by_id[repo_id].get("commit_count")
            if not isinstance(count, int) or isinstance(count, bool):
                count = commit_counts.get(str(repo_id))
            if count is None:
                skipped["commits"] += 1
                continue
            rows_by_id[repo_id]["commit_count"] = count
            low = virtual.get("min_commits")
            high = virtual.get("max_commits")
            if isinstance(low, int) and count < low:
                continue
            if isinstance(high, int) and count > high:
                continue
            kept.append(repo_id)
        return kept, 0

    return handler


def _last_commit_handler(rows_by_id: dict[int, dict], virtual: dict, skipped: dict):
    until = str(virtual["last_commit_to"])

    def handler(ids):
        kept = []
        for repo_id in ids:
            value = rows_by_id[repo_id].get("last_commit_at")
            if not isinstance(value, str) or not value:
                skipped["last_commit"] += 1
                continue
            if value[:10] <= until:
                kept.append(repo_id)
        return kept, 0

    return handler


def _geo_handler(deps, rows_by_id, virtual, budget, hook, skipped, report, cfg):
    def handler(ids):
        rows = [rows_by_id[repo_id] for repo_id in ids]
        kept, used, geo_skipped = _apply_geo(
            deps, rows, virtual, budget["remaining"], hook, report, cfg
        )
        budget["remaining"] = max(0, budget["remaining"] - used)
        skipped["geo"] += geo_skipped
        return [row["id"] for row in kept], used

    return handler


def _dockerfile_handler(deps, rows_by_id, wanted, budget, hook, skipped, report, cfg):
    def handler(ids):
        rows = [rows_by_id[repo_id] for repo_id in ids]
        kept, dockerfile_skipped, used = _apply_dockerfile(
            deps, rows, wanted, budget["remaining"], hook, report, cfg
        )
        budget["remaining"] = max(0, budget["remaining"] - used)
        skipped["dockerfile"] += dockerfile_skipped
        return [row["id"] for row in kept], used

    return handler


def _language_bytes_handler(deps, rows_by_id, virtual, budget, hook, skipped, cfg, language_bytes):
    low = virtual.get("min_language_bytes")
    high = virtual.get("max_language_bytes")
    supplied = language_bytes or {}

    def handler(ids):
        kept: list[int] = []
        used = 0
        for index, repo_id in enumerate(ids):
            if index and index % 250 == 0:
                cancellation.check()
                progress.report("enriching", index, len(ids))
            row = rows_by_id[repo_id]
            from_hydration = supplied.get(str(repo_id))
            if from_hydration:
                numeric = {
                    name: value
                    for name, value in from_hydration.items()
                    if isinstance(value, (int, float)) and not isinstance(value, bool)
                }
            elif used < max(0, budget["remaining"]) and not _deadline_expired(deps):
                used += 1
                ok, languages = _fetch_language_bytes(deps, row["full_name"], hook)
                numeric = (
                    {
                        name: value
                        for name, value in languages.items()
                        if isinstance(value, (int, float)) and not isinstance(value, bool)
                    }
                    if ok and languages
                    else {}
                )
            else:
                skipped["language_bytes"] += 1
                continue
            if not numeric:
                skipped["language_bytes"] += 1
                continue
            primary, value = max(numeric.items(), key=lambda item: item[1])
            row["language_bytes"] = int(value)
            row["primary_language"] = primary
            if isinstance(low, int) and value < low:
                continue
            if isinstance(high, int) and value > high:
                continue
            kept.append(repo_id)
        budget["remaining"] = max(0, budget["remaining"] - used)
        return kept, used

    return handler


def _deadline_expired(deps: Deps) -> bool:
    limiter = deps.limiter
    return limiter is not None and limiter.deadline is not None and limiter.deadline.remaining <= 0


def _enrich_handlers(
    deps: Deps,
    rows: list[dict],
    virtual: dict,
    budget: dict,
    hook: Callable[[httpx.Response, float], None],
    skipped: dict,
    report: dict,
    commit_counts: Mapping[str, int] | None = None,
    *,
    language_bytes: Mapping[str, Mapping[str, int]] | None = None,
    depth: str = "page",
    cfg: RunnerConfig | None = None,
) -> tuple[dict, list[str]]:
    resolved = cfg or RunnerConfig()
    rows_by_id = {row["id"]: row for row in rows}
    handlers: dict = {}
    unsupported: list[str] = []
    geo_claimed = False
    commits_claimed = False
    language_bytes_claimed = False
    for step in plan_enrichment(list(virtual), depth=depth).steps:
        if step.field in ("min_stars", "team_topic"):
            handlers[step.field] = _record_handler(rows_by_id, step.field, virtual)
        elif step.field in ("min_commits", "max_commits"):
            if not commits_claimed:
                handlers[step.field] = _commit_handler(
                    rows_by_id, virtual, commit_counts or {}, skipped
                )
                commits_claimed = True
        elif step.field == "last_commit_to":
            handlers[step.field] = _last_commit_handler(rows_by_id, virtual, skipped)
        elif step.field in ("min_language_bytes", "max_language_bytes"):
            if not language_bytes_claimed:
                handlers[step.field] = _language_bytes_handler(
                    deps, rows_by_id, virtual, budget, hook, skipped, resolved, language_bytes
                )
                language_bytes_claimed = True
        elif step.field in ("owner_country", "min_geo_confidence"):
            if not geo_claimed:
                handlers[step.field] = _geo_handler(
                    deps, rows_by_id, virtual, budget, hook, skipped, report, resolved
                )
                geo_claimed = True
        elif step.field == "has_dockerfile":
            handlers[step.field] = _dockerfile_handler(
                deps,
                rows_by_id,
                virtual.get("has_dockerfile"),
                budget,
                hook,
                skipped,
                report,
                resolved,
            )
        else:
            unsupported.append(step.field)
    return handlers, unsupported


def _payload_item(row: dict, virtual: dict) -> RunPayloadItem:
    badges = dict(virtual)
    if "has_dockerfile" in row:
        badges["has_dockerfile"] = row["has_dockerfile"]
    if "commit_count" in row:
        badges["commit_count"] = row["commit_count"]
    if "last_commit_at" in row:
        badges["last_commit_at"] = row["last_commit_at"]
    if "language_bytes" in row:
        badges["language_bytes"] = row["language_bytes"]
    return RunPayloadItem(
        repo_id=row["id"],
        full_name=row["full_name"],
        stargazers=row["stargazers"],
        repo_created_at=_iso(row.get("repo_created_at")),
        commit_count=row.get("commit_count"),
        pushed_at=row["pushed_at"],
        archived=row["archived"],
        language=row["language"],
        license_spdx=row["license_spdx"],
        country_iso=row.get("country_iso"),
        geo_confidence=row.get("geo_confidence"),
        virtuals=badges,
    )


def _r44_warnings(virtual: dict) -> list[str]:
    return [
        f"`{name}` is recorded but unenforceable in this run; results are incomplete"
        for name in _R44_VIRTUALS
        if name in virtual
    ]


def _as_number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _sort_key(item: dict, sort: str | None) -> tuple:
    if sort == "forks":
        primary: object = _as_number(item.get("forks_count"))
    elif sort == "updated":
        primary = item.get("pushed_at") or ""
    else:
        primary = _as_number(item.get("stargazers"))
    return (primary, item.get("pushed_at") or "", _as_number(item.get("id")))


def apply_sort(items: list[dict], sort: str | None, order: str | None) -> list[dict]:
    if not items or sort == "help-wanted-issues":
        return items
    return sorted(items, key=lambda item: _sort_key(item, sort), reverse=order != "asc")


def run_filter(
    deps: Deps,
    spec: FilterSpec,
    *,
    config: RunnerConfig | None = None,
    run_id: int | None = None,
) -> RunPayload:
    cfg = config or RunnerConfig()
    if deps.limiter is not None:
        seconds = (
            cfg.request_deadline_seconds
            if cfg.request_deadline_seconds is not None
            else request_deadline_seconds()
        )
        deps.limiter.bind_deadline(Deadline(seconds))
    try:
        return _run_filter(deps, spec, config=config, run_id=run_id)
    finally:
        if deps.limiter is not None:
            deps.limiter.bind_deadline(None)
        if deps.audit_buffer is not None:
            deps.audit_buffer.flush()


def _run_filter(
    deps: Deps,
    spec: FilterSpec,
    *,
    config: RunnerConfig | None = None,
    run_id: int | None = None,
) -> RunPayload:
    cfg = config or RunnerConfig()
    ledger = audit.PointsLedger()
    virtual = dict(spec.virtual)
    warnings = _r44_warnings(virtual)
    query = spec_to_query(spec)
    timings: dict[str, float] = {}
    started = time.perf_counter()
    total_count = pipeline.count_total(deps, query, run_id=run_id, ledger=ledger)
    timings["count"] = time.perf_counter() - started
    started = time.perf_counter()
    stats = pipeline.run_search_discovery(
        deps,
        query,
        max_shards=cfg.max_shards,
        max_pages=spec.max_pages,
        total_count=total_count,
        discovery_concurrency=cfg.discovery_concurrency,
        run_id=run_id,
        ledger=ledger,
    )
    timings["discovery"] = time.perf_counter() - started
    if stats.incomplete_shards > 0:
        warnings.append(
            f"{stats.incomplete_shards} discovery shard(s) incomplete; results are partial"
        )
    if stats.deadline_hit:
        warnings.append("the run deadline was reached during discovery; results are incomplete")
    if stats.page_capped_shards > 0:
        warnings.append(
            f"{stats.page_capped_shards} discovery shard(s) hit the page cap "
            f"(max_pages={spec.max_pages}) with more pages available; results are incomplete"
        )
    if stats.plan_capped:
        warnings.append(
            f"discovery shard plan stopped at max_shards={cfg.max_shards}; results are incomplete"
        )
    if stats.skipped > 0:
        warnings.append(
            f"{stats.skipped} search result(s) could not be saved (invalid repo data); "
            "results are incomplete"
        )
    unique_found = len(stats.repo_ids)
    if total_count is not None and unique_found < total_count:
        warnings.append(
            f"collected {unique_found} unique repos of ~{total_count} matching; "
            "results are incomplete"
        )
    hydration_hook = _audit_hook(deps, run_id=run_id, phase="hydration", ledger=ledger)
    started = time.perf_counter()
    ordered = _ordered_rows(deps.engine, list(stats.repo_ids))
    timings["candidates"] = time.perf_counter() - started
    missing_local = max(0, unique_found - len(ordered))
    if missing_local > 0:
        warnings.append(
            f"{missing_local} discovered repo(s) are unavailable locally (deleted or missing "
            "owner); results are incomplete"
        )
    dropped_candidates = max(0, len(ordered) - cfg.max_candidates)
    if dropped_candidates > 0:
        warnings.append(
            f"{dropped_candidates} candidate(s) dropped by max_candidates="
            f"{cfg.max_candidates}; results are incomplete"
        )
    candidates = ordered[: cfg.max_candidates]
    dropped_hydration = max(0, len(candidates) - cfg.max_hydrate)
    if dropped_hydration > 0:
        warnings.append(
            f"{dropped_hydration} repo(s) not hydrated due to max_hydrate="
            f"{cfg.max_hydrate}; results are incomplete"
        )
    cancellation.check()
    progress.report("hydrating", 0, len(candidates), fetched=stats.fetched)
    started = time.perf_counter()
    hydration = _hydrate(
        deps,
        candidates,
        cfg,
        hydration_hook,
        on_progress=lambda done, total: progress.report(
            "hydrating", done, total, fetched=stats.fetched
        ),
        on_apply_progress=lambda done, total: progress.report(
            "saving", done, total, fetched=stats.fetched
        ),
    )
    timings["hydration"] = time.perf_counter() - started
    timings["hydration_fetch"] = hydration.fetch_seconds
    timings["hydration_apply"] = hydration.apply_seconds
    graphql_report: dict[str, object] = {"hydration": hydration.batch}
    if hydration.unresolved:
        sample = "; ".join(
            f"{name}: {reason}" for name, reason in list(hydration.unresolved.items())[:3]
        )
        warnings.append(
            f"{len(hydration.unresolved)} repo(s) could not be hydrated ({sample}); "
            "results are incomplete"
        )
    deferred = hydration.batch.get("deferred", 0)
    if isinstance(deferred, int) and deferred > 0:
        warnings.append(
            f"{deferred} repo(s) deferred: the GraphQL point reserve or the "
            "secondary-limit budget was reached; results are incomplete"
        )
    if hydration.tombstoned > 0:
        warnings.append(
            f"{hydration.tombstoned} repo(s) were deleted or private when checked; "
            "results are incomplete"
        )
    rows = _ordered_rows(deps.engine, [row["id"] for row in candidates])
    # Hydration already obtains default-branch totalCount for every resolved
    # repository. Preserve it for analysis even when no commit filter was used.
    for row in rows:
        count = hydration.commit_counts.get(str(row["id"]))
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            row["commit_count"] = count
        last_commit_at = hydration.last_commit_at.get(str(row["id"]))
        if last_commit_at:
            row["last_commit_at"] = last_commit_at
    budget = {"remaining": cfg.max_enrich}
    skipped = {"geo": 0, "dockerfile": 0, "commits": 0, "language_bytes": 0, "last_commit": 0}
    started = time.perf_counter()
    enrich_hook = _audit_hook(deps, run_id=run_id, phase="enrich", ledger=ledger)
    geo_used = _resolve_owner_geo(
        deps,
        rows,
        fetch_missing=False,
        budget=budget["remaining"],
        hook=enrich_hook,
        report=graphql_report,
        cfg=cfg,
    )
    budget["remaining"] = max(0, budget["remaining"] - geo_used)
    handlers, unsupported = _enrich_handlers(
        deps,
        rows,
        virtual,
        budget,
        enrich_hook,
        skipped,
        graphql_report,
        hydration.commit_counts,
        language_bytes=hydration.language_bytes,
        cfg=cfg,
    )
    for field in unsupported:
        warnings.append(
            f"`{field}` requires full-depth enrichment, which is not wired yet; "
            "results are incomplete"
        )
    cancellation.check()
    progress.report("enriching", 0, len(rows), fetched=stats.fetched)
    survivors, segment_stats = execute_segments([row["id"] for row in rows], handlers, segments=1)
    surviving = set(survivors)
    rows = [row for row in rows if row["id"] in surviving]
    warnings.extend(segment_stats.warnings)
    timings["enrich"] = time.perf_counter() - started
    if skipped["geo"] > 0:
        warnings.append(
            f"{skipped['geo']} repo(s) skipped because owner country could not be resolved; "
            "results are incomplete"
        )
    if skipped["dockerfile"] > 0:
        warnings.append(
            f"{skipped['dockerfile']} repo(s) skipped because Dockerfile presence could not be "
            "checked; results are incomplete"
        )
    if skipped["commits"] > 0:
        warnings.append(
            f"{skipped['commits']} repo(s) could not be checked for commit count; "
            "results are incomplete"
        )
    if skipped["last_commit"] > 0:
        warnings.append(
            f"{skipped['last_commit']} repo(s) could not be checked for last commit date; "
            "results are incomplete"
        )
    if skipped["language_bytes"] > 0:
        warnings.append(
            f"{skipped['language_bytes']} repo(s) could not be checked for language bytes; "
            "results are incomplete"
        )
    if spec.sort == "help-wanted-issues":
        warnings.append(
            "sort=help-wanted-issues has no local data; survivor order kept and results are "
            "incomplete"
        )
    started = time.perf_counter()
    rows = apply_sort(rows, spec.sort, spec.order)
    items = [_payload_item(row, virtual) for row in rows]
    timings["sort_payload"] = time.perf_counter() - started
    field_stats = asdict(segment_stats)
    field_stats["geo_resolver_version"] = GEO_RESOLVER_VERSION
    field_stats["points"] = ledger.as_dict()
    field_stats["graphql"] = graphql_report
    return RunPayload(
        total_count=total_count,
        fetched=stats.fetched,
        incomplete=bool(warnings) or bool(segment_stats.warnings) or stats.incomplete_shards > 0,
        warnings=warnings,
        items=items,
        field_stats=field_stats,
        updated=stats.updated,
        unchanged=stats.unchanged,
        skipped=stats.skipped,
        timings=timings,
        result_summary={"token_pool": _token_pool_summary(cfg.pool)},
    )


def _token_pool_summary(pool: TokenPool | None) -> dict[str, object]:
    if pool is None:
        return {"mode": "single"}
    return {"mode": "pool4", **pool.stats()}


def make_runner(deps: Deps, *, config: RunnerConfig | None = None) -> Runner:
    cfg = config or RunnerConfig()

    def runner(run_id: int, filter_spec: dict) -> RunPayload:
        return run_filter(deps, parse_filter_spec(filter_spec), config=cfg, run_id=run_id)

    return runner
