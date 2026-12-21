from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import Engine
from starlette.concurrency import run_in_threadpool

from detect.estimate import MEASURED_SECONDS_PER_REPO, estimate, file_rest_calls
from detect.git_orchestrator import (
    API_ONLY_CHANNELS,
    GitScanConfig,
    _remove_tree,
    pr_gate_permits_from_env,
    run_git_detection,
)
from detect.orchestrator import CHANNELS, DetectConfig, run_detection
from detect.packs import OPT_IN_CHANNELS, load_frozen, pack_digest, pack_to_document
from detect.token_pool import (
    FIXED_API_TOKEN_COUNT,
    TOKEN_MODE_POOL4,
    TOKEN_MODE_SINGLE,
    DetectionTokenPool,
    token_mode_error,
)
from detect.windows import (
    DEFAULT_WINDOW,
    GRAPHQL_PAGE_SIZE,
    WINDOW_NUMERIC_MAX,
    git_depth,
    parse_window_text,
    window_label,
)
from discover.pipeline import Deps
from enrich.cloner import CloneMode, estimate_clone, free_disk_mb
from lib import audit
from lib.deadlines import clone_timeout_seconds
from lib.gh_client import API_VERSION, create_client, load_tokens, token_fingerprint
from limiter.buckets import BucketLimiter
from serve import errors
from serve.detect_spec import DetectSpecError, detect_spec_to_dict, parse_detect_spec
from serve.executor import RunExecutor, Runner, RunPayload, create_run
from serve.pages import (
    _elapsed_seconds,
    _format_span,
    _item_count,
    _run_detail_summary,
    _stamp,
    validate_csrf,
)
from serve.pages import (
    _templates as templates,
)
from serve.repo_import import (
    RepoImportError,
    import_repos_as_run,
    parse_repo_file,
    select_import_sample,
)
from store.bounded import bounded
from store.models import RunItem, Runs, TracePack
from store.settings import load_run_settings

DETECTIONS_PAGE_SIZE = 15
DETECTION_REPOS_PAGE_SIZE = 25
DETECTION_REPO_EVIDENCE_CAP = 300


class TracePackSummaryResponse(BaseModel):
    version: str
    schema_version: int
    digest: str
    active_families: int
    legacy_only_families: int
    pseudo_families: int
    rules: int
    rejections: int


class TracePackResponse(TracePackSummaryResponse):
    document: dict[str, Any]


class DetectionEvidenceResponseItem(BaseModel):
    repo_id: int
    full_name: str | None
    agent: str
    family_id: str | None
    family_name: str | None
    observed_as: str | None
    variant: str | None
    rule_id: str | None
    rule_lifecycle: str | None
    evidence_semantics: str | None
    channel: str
    forge: str | None
    role: str | None
    confidence: str | None
    provenance_ref: str | None
    is_current: bool | None
    is_historical: bool | None
    metric_eligibility: dict[str, bool] | None
    explanatory_note: str | None
    evidence: dict[str, Any]
    detected_at: datetime


class DetectionEvidenceResponse(BaseModel):
    run_id: int
    pack_version: str
    total: int
    limit: int
    offset: int
    items: list[DetectionEvidenceResponseItem] = Field(default_factory=list)


def detect_clone_root() -> str:
    return os.environ.get("GITCORPUS_CLONES_ROOT", "clones")


_FLUSH_LOCK = threading.Lock()
_FLUSH_STATE: dict[str, object] = {"phase": "idle"}


def _flush_view() -> dict[str, object]:
    """Read the flush state for a page render; a finished run shows once, then clears."""
    with _FLUSH_LOCK:
        view = dict(_FLUSH_STATE)
        if view.get("phase") in ("done", "error"):
            _FLUSH_STATE.clear()
            _FLUSH_STATE["phase"] = "idle"
    return view


def _flush_snapshot() -> dict[str, object]:
    with _FLUSH_LOCK:
        return dict(_FLUSH_STATE)


def _flush_leftovers(clone_root: str, active: set[int], state: dict[str, object]) -> None:
    candidates = [
        path
        for path in sorted(Path(clone_root).glob("detect-*"))
        if path.name[len("detect-") :].isdigit()
    ]
    state.update(
        {
            "phase": "deleting",
            "total": len(candidates),
            "done": 0,
            "deleted": 0,
            "kept": 0,
            "failed": 0,
            "current": "",
        }
    )
    for path in candidates:
        if int(path.name[len("detect-") :]) in active:
            state["kept"] = int(state["kept"]) + 1
        else:
            state["current"] = path.name
            _remove_tree(path)
            if path.exists():
                state["failed"] = int(state["failed"]) + 1
            else:
                state["deleted"] = int(state["deleted"]) + 1
        state["done"] = int(state["done"]) + 1
    state["current"] = ""


def _annotate_payload_countries(engine: Engine, payload: RunPayload) -> None:
    """Fill country fields from stored owner signals before rows are frozen.

    Detection snapshots replace ``run_items`` with the payload, so resolving
    here is what makes a fresh run report countries without a manual backfill.
    Only stored location/blog signals are used; nothing is guessed.
    """
    from serve.analysis import resolve_repo_countries

    repo_ids = [item.repo_id for item in payload.items if item.repo_id is not None]
    if not repo_ids:
        return
    countries = resolve_repo_countries(engine, repo_ids)
    for item in payload.items:
        pair = countries.get(item.repo_id)
        if pair is not None:
            item.country_iso, item.geo_confidence = pair


def _build_detection_token_pool(
    engine: Engine,
    tokens: list[str],
    channels: frozenset[str],
    *,
    max_concurrent: int,
    file_core_calls: float = 3.0,
) -> DetectionTokenPool:
    if len(tokens) != FIXED_API_TOKEN_COUNT:
        raise ValueError(
            f"API detection pooling requires exactly {FIXED_API_TOKEN_COUNT} GitHub tokens"
        )
    from serve.runner import _redis_or_fake

    redis_client = _redis_or_fake()
    per_token_concurrency = max(1, min(max_concurrent, 3))
    limiter = (
        BucketLimiter(redis_client, max_concurrent=per_token_concurrency)
        if redis_client is not None
        else None
    )
    audit_buffer = audit.AuditBuffer(engine)
    dependencies: list[Deps] = []
    try:
        for token in tokens:
            dependencies.append(
                Deps(
                    client=create_client(token),
                    engine=engine,
                    redis=redis_client,
                    limiter=limiter,
                    token_fp=token_fingerprint(token),
                    audit_buffer=audit_buffer,
                )
            )
        return DetectionTokenPool(
            dependencies,
            channels,
            max_concurrency=per_token_concurrency,
            file_core_calls=file_core_calls,
        )
    except Exception:
        for deps in dependencies:
            deps.client.close()
        raise


def _persist_detection_pool_stats(engine: Engine, run_id: int, stats: dict[str, object]) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(Runs)
            .where(Runs.id == run_id, Runs.status == "running")
            .values(result_summary={"token_pool": stats})
        )


def build_detect_runner(engine: Engine) -> Runner:
    def runner(run_id: int, spec_doc: dict) -> RunPayload:
        spec = parse_detect_spec(spec_doc)
        settings = load_run_settings(engine)
        pack = load_frozen(engine, spec.pack_version)
        # A run only ever executes channels its own pack can feed, even when the
        # stored spec predates per-pack channel validation.
        spec = dataclasses.replace(spec, channels=spec.channels & frozenset(pack.channels()))
        if spec.source in ("git", "hybrid"):
            pr_deps: list = []
            if spec.source == "hybrid":
                from serve.runner import build_deps

                hybrid_tokens = load_tokens()
                if not hybrid_tokens:
                    raise ValueError("hybrid detection needs a GitHub token for PR metadata")
                # One GraphQL point per repo: each token covers ~5,000 repos/hour,
                # so every configured token shares the PR-metadata load.
                pr_deps = [
                    build_deps(engine, token=token, max_concurrent=settings.limiter_max_concurrent)
                    for token in hybrid_tokens[:FIXED_API_TOKEN_COUNT]
                ]
            try:
                payload = run_git_detection(
                    engine,
                    run_id,
                    spec,
                    pack,
                    config=GitScanConfig(
                        depth=git_depth(spec.clone_depth),
                        pr_depth=git_depth(spec.pr_commit_depth),
                        keep=spec.clone_keep,
                        timeout=clone_timeout_seconds(),
                        workers=settings.detect_concurrency,
                        processes=4,
                        scan_root=detect_clone_root(),
                        pr_gate_permits=pr_gate_permits_from_env(),
                    ),
                    pr_deps=pr_deps,
                )
            finally:
                for deps in pr_deps:
                    deps.client.close()
        else:
            from serve.runner import build_deps

            tokens = load_tokens()
            token_error = token_mode_error(settings.api_token_mode, len(tokens))
            if token_error is not None:
                raise ValueError(token_error)
            if settings.api_token_mode == TOKEN_MODE_SINGLE:
                deps = build_deps(engine, max_concurrent=settings.limiter_max_concurrent)
                try:
                    payload = run_detection(
                        deps,
                        run_id,
                        spec,
                        pack,
                        config=DetectConfig(
                            deadline_seconds=float(settings.request_deadline_seconds),
                            concurrency=min(
                                settings.detect_concurrency, settings.limiter_max_concurrent
                            ),
                        ),
                    )
                finally:
                    deps.client.close()
            elif settings.api_token_mode == TOKEN_MODE_POOL4:
                token_pool = _build_detection_token_pool(
                    engine,
                    tokens,
                    spec.channels,
                    max_concurrent=settings.limiter_max_concurrent,
                    file_core_calls=file_rest_calls(
                        structured_content=pack.schema_version >= 2,
                        scan_mode=spec.scan_mode,
                    ),
                )
                try:
                    token_pool.preflight()
                    payload = run_detection(
                        token_pool.primary,
                        run_id,
                        spec,
                        pack,
                        config=DetectConfig(
                            deadline_seconds=float(settings.request_deadline_seconds),
                            concurrency=min(settings.detect_concurrency, token_pool.worker_limit),
                            pool_stats_reporter=lambda stats: _persist_detection_pool_stats(
                                engine, run_id, stats
                            ),
                        ),
                        token_pool=token_pool,
                    )
                finally:
                    token_pool.close()
            else:  # pragma: no cover - persisted and environment values are constrained
                raise ValueError(f"unknown API detection token mode {settings.api_token_mode!r}")
        try:
            _annotate_payload_countries(engine, payload)
        except Exception as exc:  # country enrichment must never fail a detection
            payload.warnings.append(
                f"country annotation skipped: {type(exc).__name__}: {exc}"[:300]
            )
        return payload

    return runner


def _finished_find_runs(engine: Engine, limit: int = 300) -> list[dict]:
    with engine.connect() as connection:
        rows = connection.execute(
            select(
                Runs.id,
                Runs.filter_hash,
                Runs.status,
                Runs.created_at,
                func.count(RunItem.id).label("item_count"),
            )
            .select_from(Runs)
            .outerjoin(RunItem, RunItem.run_id == Runs.id)
            .where(Runs.kind == "find", Runs.status.in_(("done", "partial")))
            .group_by(Runs.id)
            .order_by(Runs.created_at.desc(), Runs.id.desc())
            .limit(limit)
        ).mappings()
        return [
            {
                "id": row["id"],
                "hash_short": str(row["filter_hash"])[:8],
                "status": row["status"],
                "repos": int(row["item_count"] or 0),
                "when": _stamp(row["created_at"]),
            }
            for row in rows
        ]


def _detect_new_response(request: Request, engine: Engine, *, errors_: list[str], hints: list[str]):
    return templates.TemplateResponse(
        request,
        "detect_new.html",
        {
            "sources": _finished_find_runs(engine),
            "errors": errors_,
            "hints": hints,
            "csrf_token": request.state.csrf_token,
        },
        status_code=400 if errors_ else 200,
    )


def detection_number(engine: Engine, run_id: int) -> int:
    with engine.connect() as connection:
        count = connection.scalar(
            select(func.count()).select_from(Runs).where(Runs.kind == "detect", Runs.id <= run_id)
        )
    return int(count or 0)


def _run_row(engine: Engine, run_id: int):
    with engine.connect() as connection:
        return connection.execute(select(Runs).where(Runs.id == run_id)).mappings().one_or_none()


def _pack_versions(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return [
            str(row[0])
            for row in connection.execute(
                select(TracePack.version).order_by(TracePack.frozen_at.desc(), TracePack.version)
            )
        ]


def _pack_summary(pack) -> dict[str, object]:
    return {
        "version": pack.version,
        "schema_version": pack.schema_version,
        "digest": pack_digest(pack),
        "active_families": sum(family.category == "active" for family in pack.families),
        "legacy_only_families": sum(family.category == "legacy-only" for family in pack.families),
        "pseudo_families": sum(family.category == "pseudo" for family in pack.families),
        "rules": (
            len(pack.rules)
            if pack.schema_version >= 2
            else sum(
                len(channel)
                for channel in (
                    pack.authors,
                    pack.files,
                    pack.branches,
                    pack.labels,
                    pack.bots,
                )
            )
        ),
        "rejections": len(pack.rejections),
    }


def _pack_summaries(engine: Engine) -> list[dict[str, object]]:
    return [_pack_summary(load_frozen(engine, version)) for version in _pack_versions(engine)]


def _pack_option(pack) -> dict[str, object]:
    """What the options page may offer for one pack: its own roster and channels.

    Nothing here is shared across packs, so switching packs can never carry an
    agent or a channel from one pack into a run of another.
    """
    categories = pack.roster_categories()
    return {
        "agents": [{"name": name, "category": categories[name]} for name in pack.roster()],
        "channels": list(pack.channels()),
        "default_channels": list(pack.default_channels()),
    }


def _pack_ui(engine: Engine) -> tuple[list[dict[str, object]], dict[str, dict[str, object]]]:
    """Summaries plus the per-pack roster/channel map for every frozen pack."""
    packs = [load_frozen(engine, version) for version in _pack_versions(engine)]
    summaries = []
    for pack in packs:
        summary = _pack_summary(pack)
        summary["agent_count"] = len(pack.roster())
        summary["channel_count"] = len(pack.channels())
        summaries.append(summary)
    return summaries, {pack.version: _pack_option(pack) for pack in packs}


def _candidate_count(engine: Engine, run_id: int) -> int:
    with engine.connect() as connection:
        count = connection.scalar(
            select(func.count()).select_from(RunItem).where(RunItem.run_id == run_id)
        )
    return int(count or 0)


# Depth fields shown in the Scope section for every method: (form name, label).
DEPTH_FIELDS = (
    ("commit_depth", "Commit depth"),
    ("pr_depth", "PR depth"),
    ("pr_commit_depth", "Commits per PR"),
)
DEPTH_SUGGESTIONS = ("25", "50", "100", "250", "500", "1000", "max")


def depth_inputs(
    values: Mapping[str, object],
) -> tuple[dict[str, int | None], dict[str, str], list[str]]:
    """Read the three depth fields: (windows by field, raw text, errors).

    Blank keeps the default of 100; ``max`` (or ``all``) means no cap. A
    client that still posts only ``clone_depth`` keeps it as the commit depth.
    """
    parsed: dict[str, int | None] = {}
    raw: dict[str, str] = {}
    problems: list[str] = []
    legacy_clone = str(values.get("clone_depth") or "").strip()
    for name, label in DEPTH_FIELDS:
        text = str(values.get(name) or "").strip()
        if not text and name == "commit_depth" and legacy_clone:
            text = legacy_clone
        raw[name] = text or str(DEFAULT_WINDOW)
        value = parse_window_text(text)
        if isinstance(value, str) or (
            isinstance(value, int) and not 1 <= value <= WINDOW_NUMERIC_MAX
        ):
            problems.append(
                f"{label} must be a whole number from 1 to {WINDOW_NUMERIC_MAX:,} or max."
            )
            parsed[name] = DEFAULT_WINDOW
        else:
            parsed[name] = value
    return parsed, raw, problems


def _history_pages(
    engine: Engine, run_id: int, repos: int, commit_window: int | None
) -> tuple[float, bool]:
    """Average 100-commit GraphQL pages per repo for a commit window.

    Uses each repo's frozen commit count where known, so "max" is priced by
    real history size. Returns (pages, exact) — exact is False when a Max
    window met repos without a stored commit count.
    """
    if commit_window is not None and commit_window <= GRAPHQL_PAGE_SIZE:
        return 1.0, True
    if repos <= 0:
        return 1.0, True
    with engine.connect() as connection:
        counts = list(
            connection.scalars(
                select(RunItem.commit_count)
                .where(RunItem.run_id == run_id)
                .order_by(RunItem.stargazers.desc().nullslast(), RunItem.repo_id)
                .limit(repos)
            )
        )
    if not counts:
        return 1.0, True
    exact = True
    pages = 0
    for count in counts:
        if isinstance(count, int) and count >= 0:
            commits = count if commit_window is None else min(count, commit_window)
        elif commit_window is not None:
            commits = commit_window
        else:
            exact = False
            commits = GRAPHQL_PAGE_SIZE
        pages += max(1, math.ceil(commits / GRAPHQL_PAGE_SIZE))
    return pages / len(counts), exact


def latest_detect_for_run(engine: Engine, run_id: int):
    with engine.connect() as connection:
        return (
            connection.execute(
                select(Runs)
                .where(Runs.kind == "detect", Runs.source_run_id == run_id)
                .order_by(Runs.created_at.desc(), Runs.id.desc())
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )


def _options_context(
    engine: Engine,
    run_id: int,
    *,
    errors_: list[str],
    hints: list[str],
    pack_version: str | None = None,
    selected_agents: list[str] | None = None,
    selected_channels: list[str] | None = None,
    scan_mode: str = "full",
    depths: Mapping[str, str] | None = None,
) -> dict:
    summaries, pack_options = _pack_ui(engine)
    versions = [str(summary["version"]) for summary in summaries]
    selected = pack_version if pack_version in pack_options else (versions[0] if versions else "")
    option = pack_options.get(selected, {"agents": [], "channels": [], "default_channels": []})
    agents = list(option["agents"])
    channels = list(option["channels"])
    names = {str(agent["name"]) for agent in agents}
    agents_checked = names if selected_agents is None else names & set(selected_agents)
    channels_checked = (
        set(option["default_channels"])
        if selected_channels is None
        else set(channels) & set(selected_channels)
    )
    source_run = _run_row(engine, run_id)
    import_info = ((source_run or {}).get("filter_spec") or {}).get("import")
    return {
        "source": {"id": run_id, "eligible": True, "status": "done"},
        "packs": summaries,
        "pack_options": pack_options,
        "selected_pack": selected,
        "agents": agents,
        "agents_checked": agents_checked,
        "channels": channels,
        "channels_checked": channels_checked,
        "channel_notes": CHANNEL_NOTES,
        "candidate_count": _candidate_count(engine, run_id),
        "scan_mode": scan_mode,
        "depth_fields": DEPTH_FIELDS,
        "depth_suggestions": DEPTH_SUGGESTIONS,
        "depths": {name: (depths or {}).get(name, str(DEFAULT_WINDOW)) for name, _ in DEPTH_FIELDS},
        "errors": errors_,
        "hints": hints,
        "import_info": import_info,
    }


CHANNEL_NOTES = {
    "file": "Tree + .gitignore + content probes · 2+ REST calls",
    "author": "Commit author/committer identities · shares the history call",
    "branch": "PR head branches · shares the PR call",
    "hidden_ref": (
        "Opt-in checkpoint/recovery namespaces · up to 6 bounded REST calls or "
        "targeted git metadata"
    ),
    "label": "PR labels · shares the PR call",
    "bot": "Generic CI bots, QA evidence only · shares the history call",
    "commit_trailer": "Co-author / generated-by trailers · shares the history call",
    "pr_metadata": "PR author, body marker, PR→commit propagation · 1 GraphQL call",
    "issue": "Agent users in issues and PR comments · 1 GraphQL call",
}


def _first_signal_label(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return moment.strftime("%Y-%m-%d %H:%M UTC")


def _ratio_label(value: object) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    return f"{float(value) * 100:.1f}%"


def _evidence_summary(evidence: dict) -> str:
    if "path" in evidence:
        suffix = " (hidden via .gitignore)" if evidence.get("source") == "gitignore" else ""
        return f"{evidence['path']}{suffix}"
    if "commit" in evidence and "snippet" in evidence:
        return f"{evidence['commit']}: {evidence['snippet']}"
    if "commit" in evidence and evidence.get("propagated"):
        return f"PR #{evidence.get('pr')} → commit {evidence['commit']}"
    if "pr" in evidence and "head" in evidence:
        return f"PR #{evidence['pr']} branch {evidence['head']}"
    if "pr" in evidence and "label" in evidence:
        return f"PR #{evidence['pr']} label {evidence['label']}"
    if "pr" in evidence and "snippet" in evidence:
        return f"PR #{evidence['pr']} body marker"
    if "pr" in evidence and "author" in evidence:
        return f"PR #{evidence['pr']} author {evidence['author']}"
    if "login" in evidence and "number" in evidence:
        return f"{evidence.get('role')} of #{evidence['number']} ({evidence['login']})"
    if "commit" in evidence and "field" in evidence:
        return f"commit {evidence['commit']} ({evidence['field']} match)"
    return json.dumps(evidence, sort_keys=True)[:120]


def _detection_filter_state(request: Request) -> dict:
    params = request.query_params
    return {
        "signal": params.get("signal") in ("1", "true", "on"),
        "agent": (params.get("agent") or "").strip(),
        "channel": (params.get("channel") or "").strip(),
        "state": (params.get("state") or "").strip(),
        "semantics": (params.get("semantics") or "").strip(),
    }


def _detection_filter_href(page: int, filters: dict) -> str:
    query = {"page": str(page)}
    if filters["signal"]:
        query["signal"] = "1"
    if filters["agent"]:
        query["agent"] = filters["agent"]
    if filters["channel"]:
        query["channel"] = filters["channel"]
    if filters["state"]:
        query["state"] = filters["state"]
    if filters["semantics"]:
        query["semantics"] = filters["semantics"]
    return "?" + urlencode(query)


_SKIP_SCAN_COLUMNS = frozenset({"rule_lifecycle", "evidence_semantics"})


def _distinct_evidence_values(connection, run_id: int, column: str) -> list[str]:
    """Distinct non-null values of ``column`` in one run's evidence, sorted.

    A plain ``SELECT DISTINCT`` reads every evidence row of the run (or, when
    the planner guesses wrong, the whole table) — tens of seconds on a large
    run, on every page view. This walks the ``(run_id, column, repo_id)`` index
    one value at a time instead (a skip scan), so the cost is one index probe
    per distinct value, independent of how much evidence the run holds.
    """
    if column not in _SKIP_SCAN_COLUMNS:
        raise ValueError(f"no skip-scan index for {column!r}")
    statement = text(
        "WITH RECURSIVE walk(value) AS ("
        f" (SELECT {column} FROM detection_evidence"
        f"  WHERE run_id = :run AND {column} IS NOT NULL ORDER BY {column} LIMIT 1)"
        " UNION ALL"
        f" SELECT (SELECT {column} FROM detection_evidence"
        f"  WHERE run_id = :run AND {column} > walk.value ORDER BY {column} LIMIT 1)"
        " FROM walk WHERE walk.value IS NOT NULL"
        ") SELECT value FROM walk WHERE value IS NOT NULL"
    )
    return [str(row[0]) for row in connection.execute(statement, {"run": run_id})]


def detect_detail_response(request: Request, engine: Engine, row) -> HTMLResponse:
    run_id = int(row["id"])
    raw_page = request.query_params.get("page", "").strip()
    page_number = int(raw_page) if raw_page.isdigit() and int(raw_page) > 0 else 1
    filters = _detection_filter_state(request)
    agent_filter = filters["agent"]
    channel_filter = filters["channel"]
    state_filter = filters["state"]
    semantics_filter = filters["semantics"]
    filtering = bool(
        filters["signal"] or agent_filter or channel_filter or state_filter or semantics_filter
    )

    evidence_clauses: list[str] = []
    evidence_params: dict[str, object] = {"run": run_id}
    if agent_filter:
        evidence_clauses.append("agent = :agent")
        evidence_params["agent"] = agent_filter
    if channel_filter:
        evidence_clauses.append("channel = :channel")
        evidence_params["channel"] = channel_filter
    if state_filter == "current":
        evidence_clauses.append("is_current IS TRUE")
    elif state_filter == "historical":
        evidence_clauses.append("is_historical IS TRUE")
    elif state_filter:
        evidence_clauses.append("rule_lifecycle = :state")
        evidence_params["state"] = state_filter
    if semantics_filter:
        evidence_clauses.append("evidence_semantics = :semantics")
        evidence_params["semantics"] = semantics_filter
    if filters["signal"]:
        evidence_clauses.append("channel <> 'bot'")
        evidence_clauses.append(
            "COALESCE((metric_eligibility->>'repository_presence')::boolean, true)"
        )
    evidence_filter_where = "".join(f" AND {clause}" for clause in evidence_clauses)

    unfiltered_total = _item_count(engine, run_id)
    if filtering:
        with engine.connect() as connection:
            total_repos = int(
                connection.execute(
                    text(
                        "SELECT count(*) FROM ("
                        " SELECT DISTINCT repo_id FROM detection_evidence"
                        f" WHERE run_id = :run{evidence_filter_where}"
                        ") m JOIN run_items i ON i.run_id = :run AND i.repo_id = m.repo_id"
                    ),
                    evidence_params,
                ).scalar_one()
            )
    else:
        total_repos = unfiltered_total
    pages = max(1, (total_repos + DETECTION_REPOS_PAGE_SIZE - 1) // DETECTION_REPOS_PAGE_SIZE)
    page_number = min(page_number, pages)
    summary = _run_detail_summary(row, unfiltered_total)
    with engine.connect() as connection:
        if filtering:
            item_rows = (
                connection.execute(
                    text(
                        "SELECT i.repo_id, i.full_name, i.stargazers, i.detection"
                        " FROM ("
                        " SELECT DISTINCT repo_id FROM detection_evidence"
                        f" WHERE run_id = :run{evidence_filter_where}"
                        ") m JOIN run_items i ON i.run_id = :run AND i.repo_id = m.repo_id"
                        " ORDER BY i.stargazers DESC NULLS LAST, i.repo_id"
                        " OFFSET :offset LIMIT :limit"
                    ),
                    {
                        **evidence_params,
                        "offset": (page_number - 1) * DETECTION_REPOS_PAGE_SIZE,
                        "limit": DETECTION_REPOS_PAGE_SIZE,
                    },
                )
                .mappings()
                .all()
            )
        else:
            item_rows = (
                connection.execute(
                    text(
                        "SELECT i.repo_id, i.full_name, i.stargazers, i.detection"
                        " FROM run_items i WHERE i.run_id = :run"
                        " ORDER BY i.stargazers DESC NULLS LAST, i.repo_id"
                        " OFFSET :offset LIMIT :limit"
                    ),
                    {
                        "run": run_id,
                        "offset": (page_number - 1) * DETECTION_REPOS_PAGE_SIZE,
                        "limit": DETECTION_REPOS_PAGE_SIZE,
                    },
                )
                .mappings()
                .all()
            )
        filter_agents = [
            str(row[0])
            for row in connection.execute(
                text(
                    "SELECT DISTINCT agent FROM detection_repo_filters"
                    " WHERE run_id = :run ORDER BY agent"
                ),
                {"run": run_id},
            )
        ]
        filter_channels = [
            str(row[0])
            for row in connection.execute(
                text(
                    "SELECT DISTINCT channel FROM detection_repo_filters"
                    " WHERE run_id = :run ORDER BY channel"
                ),
                {"run": run_id},
            )
        ]
        filter_states = _distinct_evidence_values(connection, run_id, "rule_lifecycle")
        filter_semantics = _distinct_evidence_values(connection, run_id, "evidence_semantics")
        repo_ids = [item["repo_id"] for item in item_rows if item["repo_id"] is not None]
        totals: dict[int, int] = {}
        evidence_rows: list = []
        if repo_ids:
            evidence_where = "WHERE run_id = :run AND repo_id = ANY(:ids)"
            if evidence_clauses:
                evidence_where += " AND " + " AND ".join(evidence_clauses)
            evidence_params["ids"] = repo_ids
            totals = {
                int(repo_id): int(count)
                for repo_id, count in connection.execute(
                    text(
                        "SELECT repo_id, count(*) FROM detection_evidence"
                        f" {evidence_where} GROUP BY repo_id"
                    ),
                    evidence_params,
                ).all()
            }
            evidence_rows = list(
                connection.execute(
                    text(
                        "SELECT repo_id, agent, channel, evidence, family_name, observed_as,"
                        " rule_lifecycle, evidence_semantics, role, is_current, is_historical,"
                        " explanatory_note FROM ("
                        " SELECT repo_id, agent, channel, evidence, family_name, observed_as,"
                        " rule_lifecycle, evidence_semantics, role, is_current, is_historical,"
                        " explanatory_note,"
                        " row_number() OVER (PARTITION BY repo_id ORDER BY agent, channel, id)"
                        " AS rank FROM detection_evidence"
                        f" {evidence_where}"
                        ") ranked WHERE rank <= :cap ORDER BY repo_id, agent, channel"
                    ),
                    {**evidence_params, "cap": DETECTION_REPO_EVIDENCE_CAP},
                ).mappings()
            )
    by_repo: dict[int, list] = {}
    for evidence in evidence_rows:
        by_repo.setdefault(evidence["repo_id"], []).append(evidence)
    repos = []
    for item in item_rows:
        rollup = item["detection"] or {}
        grouped: dict[str, list] = {}
        shown = 0
        for evidence in by_repo.get(item["repo_id"], []):
            grouped.setdefault(evidence["channel"], []).append(
                {
                    "agent": evidence["family_name"] or evidence["agent"],
                    "observed_as": evidence["observed_as"],
                    "lifecycle": evidence["rule_lifecycle"],
                    "semantics": evidence["evidence_semantics"],
                    "role": evidence["role"],
                    "is_current": evidence["is_current"],
                    "is_historical": evidence["is_historical"],
                    "note": evidence["explanatory_note"],
                    "summary": _evidence_summary(evidence["evidence"]),
                }
            )
            shown += 1
        total = int(totals.get(item["repo_id"], 0))
        repos.append(
            {
                "repo_id": item["repo_id"],
                "full_name": item["full_name"],
                "agents": rollup.get("agents", []),
                "unavailable": bool(rollup.get("unavailable")),
                "notes": rollup.get("notes", []),
                "channels": grouped,
                "channel_names": sorted(grouped),
                "evidence_shown": shown,
                "evidence_total": total,
                "evidence_truncated": total > shown,
            }
        )
    spec = row["filter_spec"] or {}
    result_summary = row["result_summary"] or {}
    windows = dict(spec.get("windows") or {"commits": 100, "prs": 100, "issues": 100})
    clone = spec.get("clone") or {}
    git_mode = spec.get("source") in ("git", "hybrid")
    hybrid_mode = spec.get("source") == "hybrid"
    if git_mode and "depth" in clone:
        windows["commits"] = clone.get("depth")
    if "pr_commits" not in windows:
        # Older specs: git walked each PR as deep as the clone; the API read 100.
        windows["pr_commits"] = windows["commits"] if git_mode else DEFAULT_WINDOW
    # Page text reads "all" for Max (null) windows.
    windows = {key: window_label(value) for key, value in windows.items()}
    first_repo = (page_number - 1) * DETECTION_REPOS_PAGE_SIZE + 1
    last_repo = min(page_number * DETECTION_REPOS_PAGE_SIZE, total_repos)
    repos_label = f"repos {first_repo}–{last_repo} of {total_repos}"
    if filtering:
        repos_label += " (filtered)"
    return templates.TemplateResponse(
        request,
        "detect_detail.html",
        {
            "run": summary,
            "detection": {
                "number": detection_number(engine, run_id),
                "source_run_id": row["source_run_id"],
                "summary": result_summary,
                "first_signal_label": _first_signal_label(result_summary.get("first_signal_at")),
                "ratio_label": _ratio_label(result_summary.get("commit_ratio")),
                "windows": windows,
                "git_mode": git_mode,
                "hybrid_mode": hybrid_mode,
                "fast_mode": spec.get("scan_mode") == "fast",
                "repos": repos,
                "page": page_number,
                "pages": pages,
                "total_repos": total_repos,
                "repos_label": repos_label,
                "filter_agents": filter_agents,
                "filter_channels": filter_channels,
                "filter_states": filter_states,
                "filter_semantics": filter_semantics,
                "filters": {"active": filtering, **filters},
                "prev_href": (
                    _detection_filter_href(page_number - 1, filters) if page_number > 1 else None
                ),
                "next_href": (
                    _detection_filter_href(page_number + 1, filters)
                    if page_number < pages
                    else None
                ),
            },
            "csrf_token": request.state.csrf_token,
        },
    )


def register_detect(
    application: FastAPI,
    *,
    engine_factory: Callable[[], Engine],
    executor_factory: Callable[[], RunExecutor],
    runner_factory: Callable[[], Runner],
    clone_disk_free: Callable[[str], float] | None = None,
    clone_root: str = "clones",
) -> None:
    @application.get("/api/trace-packs", response_model=list[TracePackSummaryResponse])
    def trace_pack_api():
        return _pack_summaries(engine_factory())

    @application.get("/api/trace-packs/{version}", response_model=TracePackResponse)
    def trace_pack_detail_api(version: str):
        try:
            pack = load_frozen(engine_factory(), version)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="trace pack not found") from exc
        return {**_pack_summary(pack), "document": pack_to_document(pack)}

    @application.get(
        "/api/detections/{run_id}/evidence",
        response_model=DetectionEvidenceResponse,
    )
    def detection_evidence_api(
        run_id: int,
        limit: int = Query(100, ge=1, le=1_000),
        offset: int = Query(0, ge=0),
        family_id: str | None = None,
        lifecycle: str | None = None,
        semantics: str | None = None,
        channel: str | None = None,
        forge: str | None = None,
        current: bool | None = None,
        historical: bool | None = None,
    ):
        engine = engine_factory()
        with engine.connect() as connection:
            run = (
                connection.execute(select(Runs.kind, Runs.filter_spec).where(Runs.id == run_id))
                .mappings()
                .one_or_none()
            )
            if run is None or run["kind"] != "detect":
                raise HTTPException(status_code=404, detail="detection run not found")
            clauses = ["e.run_id = :run"]
            params: dict[str, object] = {"run": run_id, "limit": limit, "offset": offset}
            for name, value, column in (
                ("family_id", family_id, "e.family_id"),
                ("lifecycle", lifecycle, "e.rule_lifecycle"),
                ("semantics", semantics, "e.evidence_semantics"),
                ("channel", channel, "e.channel"),
                ("forge", forge, "e.forge"),
            ):
                if value:
                    clauses.append(f"{column} = :{name}")
                    params[name] = value
            if current is not None:
                clauses.append("e.is_current IS NOT DISTINCT FROM :current")
                params["current"] = current
            if historical is not None:
                clauses.append("e.is_historical IS NOT DISTINCT FROM :historical")
                params["historical"] = historical
            where = " AND ".join(clauses)
            total = int(
                connection.scalar(
                    text(f"SELECT count(*) FROM detection_evidence e WHERE {where}"), params
                )
                or 0
            )
            rows = (
                connection.execute(
                    text(
                        "SELECT e.repo_id, i.full_name, e.agent, e.family_id, e.family_name,"
                        " e.observed_as, e.variant, e.rule_id, e.rule_lifecycle,"
                        " e.evidence_semantics, e.channel, e.forge, e.role, e.confidence,"
                        " e.provenance_ref, e.is_current, e.is_historical, e.metric_eligibility,"
                        " e.explanatory_note, e.evidence, e.detected_at"
                        " FROM detection_evidence e LEFT JOIN run_items i"
                        " ON i.run_id = e.run_id AND i.repo_id = e.repo_id"
                        f" WHERE {where} ORDER BY e.repo_id, e.agent, e.channel, e.id"
                        " OFFSET :offset LIMIT :limit"
                    ),
                    params,
                )
                .mappings()
                .all()
            )
        spec = run["filter_spec"] if isinstance(run["filter_spec"], dict) else {}
        return {
            "run_id": run_id,
            "pack_version": str(spec.get("pack_version") or ""),
            "total": total,
            "limit": limit,
            "offset": offset,
            # Normalize to UTC so the payload does not depend on the DB session TimeZone.
            "items": [{**row, "detected_at": row["detected_at"].astimezone(UTC)} for row in rows],
        }

    @application.get("/detections", response_class=HTMLResponse)
    def detections_page(request: Request):
        engine = engine_factory()
        raw_page = request.query_params.get("page", "").strip()
        page_number = int(raw_page) if raw_page.isdigit() and int(raw_page) > 0 else 1
        with engine.connect() as connection:
            total = int(
                connection.scalar(
                    select(func.count()).select_from(Runs).where(Runs.kind == "detect")
                )
                or 0
            )
            pages = max(1, (total + DETECTIONS_PAGE_SIZE - 1) // DETECTIONS_PAGE_SIZE)
            page_number = min(page_number, pages)
            rows = list(
                connection.execute(
                    select(Runs)
                    .where(Runs.kind == "detect")
                    .order_by(Runs.id.desc())
                    .offset((page_number - 1) * DETECTIONS_PAGE_SIZE)
                    .limit(DETECTIONS_PAGE_SIZE)
                ).mappings()
            )
            numbers = {
                int(numbered_id): int(number)
                for numbered_id, number in connection.execute(
                    select(Runs.id, func.row_number().over(order_by=Runs.id)).where(
                        Runs.kind == "detect"
                    )
                )
            }
        return templates.TemplateResponse(
            request,
            "detect_list.html",
            {
                "detections": [
                    {
                        "id": row["id"],
                        "number": numbers.get(int(row["id"])),
                        "status": row["status"],
                        "source_run_id": row["source_run_id"],
                        "started": _stamp(row["created_at"]),
                        "duration": _format_span(_elapsed_seconds(row)) or "—",
                        "summary": row["result_summary"] or {},
                    }
                    for row in rows
                ],
                "page": page_number,
                "pages": pages,
                "total": total,
                "flush": _flush_view(),
                "csrf_token": request.state.csrf_token,
            },
        )

    @application.post("/detections/flush")
    async def detections_flush(request: Request):
        if not await validate_csrf(request):
            return errors.csrf_error_page(request)
        engine = engine_factory()
        with _FLUSH_LOCK:
            if _FLUSH_STATE.get("phase") in ("scanning", "deleting"):
                return RedirectResponse("/detections", status_code=303)
            _FLUSH_STATE.clear()
            _FLUSH_STATE.update(
                {
                    "phase": "scanning",
                    "total": 0,
                    "done": 0,
                    "deleted": 0,
                    "kept": 0,
                    "failed": 0,
                    "current": "",
                    "started_at": datetime.now().isoformat(timespec="seconds"),
                    "finished_at": None,
                    "error": None,
                }
            )

        def run_flush() -> None:
            try:
                with engine.connect() as connection:
                    active = {
                        int(run_id)
                        for run_id in connection.execute(
                            select(Runs.id).where(
                                Runs.kind == "detect",
                                Runs.status.in_(("queued", "running")),
                            )
                        ).scalars()
                    }
                _flush_leftovers(clone_root, active, _FLUSH_STATE)
            except Exception as exc:
                _FLUSH_STATE["phase"] = "error"
                _FLUSH_STATE["error"] = f"{type(exc).__name__}: {exc}"
            else:
                _FLUSH_STATE["phase"] = "done"
            finally:
                _FLUSH_STATE["finished_at"] = datetime.now().isoformat(timespec="seconds")

        threading.Thread(target=run_flush, name="detect-flush", daemon=True).start()
        return RedirectResponse("/detections", status_code=303)

    @application.get("/partials/detections/flush/status", response_class=HTMLResponse)
    def detections_flush_status(request: Request):
        return templates.TemplateResponse(
            request,
            "partials/flush_status.html",
            {"flush": _flush_snapshot(), "csrf_token": request.state.csrf_token},
        )

    @application.get("/detections/new", response_class=HTMLResponse)
    def detect_new_page(request: Request):
        engine = engine_factory()
        return _detect_new_response(request, engine, errors_=[], hints=[])

    @application.post("/api/detections/import/preview")
    async def detect_import_preview(request: Request):
        if not await validate_csrf(request):
            return errors.csrf_error_page(request)
        form = await request.form()
        upload = form.get("import_file")
        if upload is None or not getattr(upload, "filename", ""):
            return JSONResponse({"error": "Choose a CSV or JSON file first."}, status_code=400)
        raw = await upload.read()
        try:
            parsed = await run_in_threadpool(parse_repo_file, str(upload.filename), raw)
        except RepoImportError as exc:
            return JSONResponse({"error": exc.message, "hint": exc.hint}, status_code=400)
        return {
            "total_records": parsed.total_records,
            "usable_records": len(parsed.rows),
            "skipped_records": parsed.skipped,
        }

    @application.post("/detections/new")
    async def detect_new_submit(request: Request):
        if not await validate_csrf(request):
            return errors.csrf_error_page(request)
        form = await request.form()
        engine = engine_factory()
        upload = form.get("import_file")
        if upload is not None and getattr(upload, "filename", ""):
            raw = await upload.read()
            try:
                parsed = await run_in_threadpool(parse_repo_file, str(upload.filename), raw)
                parsed, import_metadata = select_import_sample(parsed, form.get("sample_size"))
                import_metadata["source_sha256"] = hashlib.sha256(raw).hexdigest()
            except RepoImportError as exc:
                return _detect_new_response(
                    request,
                    engine,
                    errors_=[exc.message],
                    hints=[exc.hint] if exc.hint else [],
                )
            run_id = await run_in_threadpool(
                import_repos_as_run,
                engine,
                parsed,
                name=str(upload.filename),
                import_metadata=import_metadata,
            )
            return RedirectResponse(f"/detections/from/{run_id}", status_code=303)
        source = str(form.get("source") or "").strip()
        if not source.isdigit():
            return _detect_new_response(
                request,
                engine,
                errors_=["pick a finished search or upload a CSV"],
                hints=[],
            )
        row = await run_in_threadpool(_run_row, engine, int(source))
        if row is None or row["kind"] != "find" or row["status"] not in ("done", "partial"):
            return _detect_new_response(
                request,
                engine,
                errors_=[f"search #{source} is not a finished search"],
                hints=["only searches that finished (done or partial) can be detected"],
            )
        return RedirectResponse(f"/detections/from/{row['id']}", status_code=303)

    @application.get("/detections/from/{run_id}", response_class=HTMLResponse)
    def detect_options_page(request: Request, run_id: int):
        engine = engine_factory()
        row = _run_row(engine, run_id)
        if row is None:
            return templates.TemplateResponse(
                request, "detect_options.html", {"source": None}, status_code=404
            )
        if row["kind"] != "find" or row["status"] not in ("done", "partial"):
            return templates.TemplateResponse(
                request,
                "detect_options.html",
                {"source": {"id": run_id, "eligible": False, "status": row["status"]}},
                status_code=400,
            )
        return templates.TemplateResponse(
            request,
            "detect_options.html",
            {
                **_options_context(engine, run_id, errors_=[], hints=[]),
                "csrf_token": request.state.csrf_token,
            },
        )

    @application.post("/detections/from/{run_id}")
    async def detect_start(request: Request, run_id: int):
        if not await validate_csrf(request):
            return errors.csrf_error_page(request)
        form = await request.form()
        submitted_pack = str(form.get("pack_version") or "").strip()
        submitted_agents = [str(value) for value in form.getlist("agents") if str(value).strip()]
        submitted_channels = [
            str(value) for value in form.getlist("channels") if str(value).strip()
        ]
        raw_limit = str(form.get("limit") or "").strip()
        limit: int | None = None
        if raw_limit:
            try:
                limit = int(raw_limit)
            except ValueError:
                limit = 0
        submitted_scan_mode = "fast" if str(form.get("scan_mode") or "") == "fast" else "full"
        depth_values, depth_text, depth_errors = depth_inputs(form)
        commit_depth = depth_values["commit_depth"]
        doc = {
            "version": 1,
            "kind": "detect",
            "source_run_id": run_id,
            "pack_version": submitted_pack,
            "agents": submitted_agents or None,
            "channels": submitted_channels,
            "limit": limit,
            "windows": {
                "commits": commit_depth,
                "prs": depth_values["pr_depth"],
                "issues": DEFAULT_WINDOW,
                "pr_commits": depth_values["pr_commit_depth"],
            },
            "source": str(form.get("source") or "api").strip(),
            # The commit depth is also how deep git and hybrid runs clone.
            "clone": {
                "depth": commit_depth,
                "keep": form.get("clone_keep") is not None,
            },
            "scan_mode": submitted_scan_mode,
        }
        engine = engine_factory()

        def form_context(errors_: list[str], hints: list[str]) -> dict:
            return {
                **_options_context(
                    engine,
                    run_id,
                    errors_=errors_,
                    hints=hints,
                    pack_version=submitted_pack,
                    selected_agents=submitted_agents,
                    selected_channels=submitted_channels,
                    scan_mode=submitted_scan_mode,
                    depths=depth_text,
                ),
                "csrf_token": request.state.csrf_token,
            }

        if depth_errors:
            return templates.TemplateResponse(
                request,
                "detect_options.html",
                form_context(errors_=depth_errors, hints=[]),
                status_code=400,
            )
        try:
            spec = parse_detect_spec(doc)
        except DetectSpecError as exc:
            return templates.TemplateResponse(
                request,
                "detect_options.html",
                form_context(errors_=list(exc.errors), hints=list(exc.hints)),
                status_code=400,
            )
        settings = load_run_settings(engine)
        configured_tokens = len(load_tokens())
        configured_error = token_mode_error(settings.api_token_mode, configured_tokens)
        if spec.source == "api" and configured_error is not None:
            return templates.TemplateResponse(
                request,
                "detect_options.html",
                form_context(
                    errors_=[configured_error],
                    hints=[
                        "Choose the matching API token mode under System → Limits, then "
                        "configure the required environment credentials."
                    ],
                ),
                status_code=400,
            )
        row = await run_in_threadpool(_run_row, engine, run_id)
        if row is None or row["kind"] != "find" or row["status"] not in ("done", "partial"):
            return templates.TemplateResponse(
                request,
                "detect_options.html",
                {
                    "source": {
                        "id": run_id,
                        "eligible": False,
                        "status": row["status"] if row else "missing",
                    }
                },
                status_code=400,
            )
        if await run_in_threadpool(_candidate_count, engine, run_id) == 0:
            return templates.TemplateResponse(
                request,
                "detect_options.html",
                form_context(
                    errors_=["source run has no saved results to detect"],
                    hints=[
                        "Detection needs a finished search with saved results;"
                        " run a search first or pick another."
                    ],
                ),
                status_code=400,
            )
        try:
            pack = await run_in_threadpool(load_frozen, engine, spec.pack_version)
        except KeyError:
            return templates.TemplateResponse(
                request,
                "detect_options.html",
                form_context(errors_=[f"unknown pack version {spec.pack_version!r}"], hints=[]),
                status_code=400,
            )
        if spec.agents is not None:
            unknown = sorted(set(spec.agents) - set(pack.roster()))
            if unknown:
                return templates.TemplateResponse(
                    request,
                    "detect_options.html",
                    form_context(
                        errors_=[
                            f"unknown agents for pack {spec.pack_version!r}: {', '.join(unknown)}"
                        ],
                        hints=[
                            "Pick agents from the selected pack's roster; the options"
                            " list may belong to a different pack version."
                        ],
                    ),
                    status_code=400,
                )
            if spec.agents == frozenset(pack.roster()):
                # The whole roster means "every agent this pack knows"; storing
                # it as null keeps the run identical to an unfiltered scan.
                spec = dataclasses.replace(spec, agents=None)
        unsupported = sorted(set(spec.channels) - set(pack.channels()))
        if unsupported:
            return templates.TemplateResponse(
                request,
                "detect_options.html",
                form_context(
                    errors_=[
                        f"channels not supported by pack {spec.pack_version!r}:"
                        f" {', '.join(unsupported)}"
                    ],
                    hints=[f"Pack {spec.pack_version} supports: {', '.join(pack.channels())}."],
                ),
                status_code=400,
            )
        new_id = await run_in_threadpool(
            create_run,
            engine,
            detect_spec_to_dict(spec),
            api_version=API_VERSION,
            kind="detect",
            source_run_id=run_id,
        )
        executor_factory().submit(new_id, runner_factory())
        return RedirectResponse(f"/detections/{new_id}", status_code=303)

    @application.get("/detections/{run_id}", response_class=HTMLResponse)
    def detect_page(request: Request, run_id: int):
        # Bounded: this page's evidence queries scale with the run, and the
        # status poll reloads it, so a slow query must fail fast rather than
        # pile up and exhaust the shared pool.
        engine = bounded(engine_factory())
        row = _run_row(engine, run_id)
        if row is None or row["kind"] != "detect":
            return templates.TemplateResponse(
                request, "detect_detail.html", {"run": None}, status_code=404
            )
        return detect_detail_response(request, engine, row)

    @application.get("/partials/detections/{run_id}/estimate", response_class=HTMLResponse)
    def detect_estimate_partial(request: Request, run_id: int):
        engine = engine_factory()
        row = _run_row(engine, run_id)
        if row is None:
            return HTMLResponse("run not found", status_code=404)
        raw_channels = request.query_params.getlist("channels")
        if len(raw_channels) == 1 and "," in raw_channels[0]:
            raw_channels = raw_channels[0].split(",")
        # Price only what the chosen pack can run: a channel outside the pack
        # is never executed, so it must not inflate the estimate either.
        pack_version = (request.query_params.get("pack_version") or "").strip()
        structured_content = False
        try:
            frozen_pack = load_frozen(engine, pack_version)
            pack_channels = list(frozen_pack.channels())
            structured_content = frozen_pack.schema_version >= 2
        except KeyError:
            pack_channels = list(CHANNELS)
        scan_mode = "fast" if request.query_params.get("scan_mode") == "fast" else "full"
        channels = [channel for channel in raw_channels if channel in pack_channels] or [
            channel for channel in pack_channels if channel not in OPT_IN_CHANNELS
        ]
        selected = (request.query_params.get("source") or "api").strip()
        if selected in ("git", "hybrid"):
            # The API-only channels are disabled in the form while git is
            # selected; the API estimate still prices a full API run.
            for channel in API_ONLY_CHANNELS:
                if channel in pack_channels and channel not in channels:
                    channels.append(channel)
        raw_limit = request.query_params.get("limit", "").strip()
        windows, _depth_text, depth_errors = depth_inputs(request.query_params)
        commit_window = windows["commit_depth"]
        pr_window = windows["pr_depth"]
        pr_commit_window = windows["pr_commit_depth"]
        keep = bool(request.query_params.get("clone_keep"))
        candidates = _candidate_count(engine, run_id)
        limit_value = int(raw_limit) if raw_limit.isdigit() and int(raw_limit) > 0 else None
        repos = min(candidates, limit_value) if limit_value is not None else candidates
        history_pages, history_exact = _history_pages(engine, run_id, repos, commit_window)
        # No PR counts are frozen, so a numeric window is priced at its full
        # size and Max at the one-page floor (flagged below).
        pr_pages = (
            1.0 if pr_window is None else float(max(1, math.ceil(pr_window / GRAPHQL_PAGE_SIZE)))
        )
        depth_notes: list[str] = []
        if not history_exact:
            depth_notes.append(
                "some repos have no stored commit count, so Max commit depth is priced at one"
                " page each for them"
            )
        if pr_window is None:
            depth_notes.append(
                "Max PR depth reads every pull request; the cost shown is the floor, and repos"
                " with long PR histories add one GraphQL call per 100 PRs"
            )
        if pr_commit_window is None or pr_commit_window > GRAPHQL_PAGE_SIZE:
            depth_notes.append(
                "past 100 commits per PR, each PR with more commits adds one GraphQL call per"
                " extra 100 (not counted above)"
            )
        settings = load_run_settings(engine)
        configured_tokens = len(load_tokens())
        pooled_mode = settings.api_token_mode == TOKEN_MODE_POOL4
        estimate_tokens = FIXED_API_TOKEN_COUNT if pooled_mode else 1
        estimate_concurrency = (
            min(
                settings.detect_concurrency,
                FIXED_API_TOKEN_COUNT * min(settings.limiter_max_concurrent, 3),
            )
            if pooled_mode
            else min(settings.detect_concurrency, settings.limiter_max_concurrent)
        )
        api_estimate = estimate(
            repos,
            channels,
            tokens=estimate_tokens,
            concurrency=estimate_concurrency,
            deadline_seconds=float(settings.request_deadline_seconds),
            structured_content=structured_content,
            scan_mode=scan_mode,
            seconds_per_repo=MEASURED_SECONDS_PER_REPO,
            history_pages=history_pages,
            pr_pages=pr_pages,
        )
        if structured_content and scan_mode == "full":
            api_estimate["fast_mode"] = estimate(
                repos,
                channels,
                tokens=estimate_tokens,
                concurrency=estimate_concurrency,
                structured_content=True,
                scan_mode="fast",
                seconds_per_repo=MEASURED_SECONDS_PER_REPO,
                history_pages=history_pages,
                pr_pages=pr_pages,
            )
        api_estimate["configured_tokens"] = configured_tokens
        api_estimate["token_mode"] = settings.api_token_mode
        api_estimate["pool_ready"] = (
            token_mode_error(settings.api_token_mode, configured_tokens) is None
        )
        free_mb = (
            clone_disk_free("clones") if clone_disk_free is not None else free_disk_mb("clones")
        )
        clone_estimate = estimate_clone(
            engine,
            run_id,
            limit=repos,
            mode=CloneMode.DETECT,
            disk_free_mb=free_mb,
        )
        workers = max(1, settings.detect_concurrency)
        effective_workers = min(workers, 32)
        git_estimate = {
            "repos": clone_estimate.repos,
            "estimated_mb": round(clone_estimate.estimated_mb, 1),
            "free_mb": round(free_mb, 1),
            "workers": workers,
            "depth": window_label(commit_window),
            "pr_depth": window_label(pr_window),
            "pr_commit_depth": window_label(pr_commit_window),
            "full_clone": commit_window is None,
            "keep": keep,
            "hours_low": round(clone_estimate.repos * 4.0 / effective_workers / 3600.0, 2),
            "hours_high": round(clone_estimate.repos * 12.0 / effective_workers / 3600.0, 2),
            "warnings": list(clone_estimate.warnings),
        }
        return templates.TemplateResponse(
            request,
            "partials/detect_estimate.html",
            {
                "selected": selected,
                "run_id": run_id,
                "repos": repos,
                "api": api_estimate,
                "git": git_estimate,
                "hybrid_calls": int(repos * pr_pages),
                "depth_notes": depth_notes,
                "depth_errors": depth_errors,
            },
        )

    @application.get("/partials/detections/{run_id}/status", response_class=HTMLResponse)
    def detect_status_partial(request: Request, run_id: int):
        engine = bounded(engine_factory())
        row = _run_row(engine, run_id)
        if row is None:
            return HTMLResponse("run not found", status_code=404)
        summary = _run_detail_summary(row, _item_count(engine, run_id))
        response = templates.TemplateResponse(
            request,
            "partials/detect_status.html",
            {
                "run": summary,
                "result_summary": row["result_summary"] or {},
                "cancelling": executor_factory().is_cancelled(run_id),
                "csrf_token": request.state.csrf_token,
            },
        )
        if request.headers.get("HX-Request") == "true" and not summary["polling"]:
            response.headers["HX-Refresh"] = "true"
        return response
