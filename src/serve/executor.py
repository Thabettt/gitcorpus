from __future__ import annotations

import csv
import functools
import hashlib
import itertools
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.engine import Engine

from lib import cancellation, progress
from lib.batching import chunked
from lib.cancellation import RunCancelled
from serve.countries import country_name
from store.models import RunItem, Runs

logger = logging.getLogger("gitcorpus.serve")


@dataclass
class RunPayloadItem:
    repo_id: int
    full_name: str
    stargazers: int | None = None
    repo_created_at: str | None = None
    commit_count: int | None = None
    pushed_at: str | None = None
    archived: bool | None = None
    language: str | None = None
    license_spdx: str | None = None
    country_iso: str | None = None
    geo_confidence: str | None = None
    virtuals: dict = field(default_factory=dict)
    detection: dict | None = None
    raw: dict | None = None


@dataclass
class RunPayload:
    total_count: int | None
    items: list[RunPayloadItem]
    incomplete: bool = False
    fetched: int | None = None
    warnings: list[str] = field(default_factory=list)
    field_stats: dict = field(default_factory=dict)
    result_summary: dict | None = None
    detections: list[dict] = field(default_factory=list)
    detections_source: Callable[[], Iterable[dict]] | None = None
    updated: int | None = None
    unchanged: int | None = None
    skipped: int | None = None
    timings: dict = field(default_factory=dict)


Runner = Callable[[int, dict], RunPayload]

_CSV_HEADER = [
    "id",
    "full_name",
    "stargazers",
    "pushed_at",
    "archived",
    "language",
    "license_spdx",
    "country_iso",
    "geo_confidence",
    "country",
]


def _filter_hash(filter_spec: dict) -> str:
    canonical = json.dumps(filter_spec, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _default_runner(run_id: int, filter_spec: dict) -> RunPayload:
    raise RuntimeError("no runner configured")


def _error_message(exc: BaseException) -> str:
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return (
            "could not reach GitHub: the connection kept timing out or being refused, "
            "even after retrying for several minutes; check the network, then press Resume"
        )
    text = f"{type(exc).__name__}: {exc}"
    text = text.split("\n", 1)[0]
    for marker in ("{", "Validation Failed", "upstream"):
        index = text.find(marker)
        if index > 0:
            text = text[:index].rstrip(" :")
    return text[:300]


def _snapshot_item(item: RunPayloadItem) -> dict:
    return {
        "repo_id": item.repo_id,
        "full_name": item.full_name,
        "stargazers": item.stargazers,
        "repo_created_at": item.repo_created_at,
        "commit_count": item.commit_count,
        "pushed_at": item.pushed_at,
        "archived": item.archived,
        "language": item.language,
        "license_spdx": item.license_spdx,
        "country_iso": item.country_iso,
        "geo_confidence": item.geo_confidence,
        "country": country_name(item.country_iso),
        "virtuals": item.virtuals,
        "detection": item.detection,
    }


def _bundle_item(item: RunPayloadItem) -> dict:
    return item.raw if item.raw is not None else _snapshot_item(item)


def create_run(
    engine: Engine,
    filter_spec: dict,
    *,
    api_version: str,
    kind: str = "find",
    source_run_id: int | None = None,
) -> int:
    with engine.begin() as connection:
        run_id = connection.execute(
            insert(Runs)
            .values(
                filter_hash=_filter_hash(filter_spec),
                filter_spec=filter_spec,
                api_version=api_version,
                kind=kind,
                source_run_id=source_run_id,
            )
            .returning(Runs.id)
        ).scalar_one()
    return int(run_id)


def run_status(engine: Engine, run_id: int) -> dict:
    with engine.connect() as connection:
        run = connection.execute(select(Runs).where(Runs.id == run_id)).mappings().one_or_none()
    if run is None:
        raise KeyError(run_id)
    return {
        "id": run["id"],
        "status": run["status"],
        "filter_hash": run["filter_hash"],
        "total_count": run["total_count"],
        "fetched": run["fetched"],
        "inserted": run["inserted"],
        "updated": run["updated"],
        "unchanged": run["unchanged"],
        "skipped": run["skipped"],
        "incomplete_shards": run["incomplete_shards"],
        "error": run["error"],
        "created_at": run["created_at"],
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "bundle_dir": run["bundle_dir"],
    }


_SNAPSHOT_BATCH = 1000


def _snapshot_items(
    engine: Engine,
    run_id: int,
    items: list[RunPayloadItem],
    *,
    batch_size: int = _SNAPSHOT_BATCH,
    on_progress: Callable[[int, int], None] | None = None,
) -> None:
    with engine.begin() as connection:
        connection.execute(delete(RunItem).where(RunItem.run_id == run_id))
        done = 0
        total = len(items)
        for batch in chunked(items, batch_size):
            rows = [{"run_id": run_id, **_snapshot_item(item)} for item in batch]
            connection.execute(insert(RunItem), rows)
            done += len(batch)
            if on_progress is not None:
                on_progress(done, total)


def _single_line(value: str) -> str:
    return value.replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n")


# Leading characters Excel evaluates as formulas (CSV injection); pre-quoted
# with an apostrophe so spreadsheet apps show the literal text. Plain numbers
# (+1.5, -75) are left untouched: Excel parses them as numbers, not formulas.
_NUMERIC_TEXT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


def _excel_safe(text: str) -> str:
    if not text:
        return text
    lead = text[0]
    if lead == "=" or lead == "\t":
        return "'" + text
    if lead in ("+", "-") and not _NUMERIC_TEXT.fullmatch(text):
        return "'" + text
    return text


def _csv_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _excel_safe(_single_line(value))
    return str(value)


def _write_corpus(path: Path, items: list[RunPayloadItem]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(_CSV_HEADER)
        for item in items:
            writer.writerow(
                [
                    _csv_cell(item.repo_id),
                    _csv_cell(item.full_name),
                    _csv_cell(item.stargazers),
                    _csv_cell(item.pushed_at),
                    _csv_cell(item.archived),
                    _csv_cell(item.language),
                    _csv_cell(item.license_spdx),
                    _csv_cell(item.country_iso),
                    _csv_cell(item.geo_confidence),
                    _csv_cell(country_name(item.country_iso)),
                ]
            )


EVIDENCE_CSV_HEADER = [
    "repo_id",
    "full_name",
    "agent",
    "family_id",
    "family_name",
    "observed_as",
    "variant",
    "rule_id",
    "rule_lifecycle",
    "evidence_semantics",
    "channel",
    "forge",
    "role",
    "confidence",
    "provenance_ref",
    "is_current",
    "is_historical",
    "repository_presence_eligible",
    "current_presence_eligible",
    "activity_eligible",
    "authorship_eligible",
    "generated_code_eligible",
    "current_ratio_eligible",
    "historical_attribution_eligible",
    "explanatory_note",
    "detected_at",
    "commit_sha",
    "path",
    "path_source",
    "file_size",
    "file_empty",
    "file_generic",
    "file_weight",
    "pr_number",
    "branch_head",
    "branch_match",
    "label",
    "issue_number",
    "issue_role",
    "login",
    "identity_field",
    "snippet",
    "propagated",
    "country_iso",
    "country",
    "evidence_json",
]

_FLAT_EVIDENCE_KEYS = (
    ("commit", "commit_sha"),
    ("path", "path"),
    ("source", "path_source"),
    ("size", "file_size"),
    ("empty", "file_empty"),
    ("generic", "file_generic"),
    ("weight", "file_weight"),
    ("pr", "pr_number"),
    ("head", "branch_head"),
    ("match", "branch_match"),
    ("label", "label"),
    ("number", "issue_number"),
    ("role", "issue_role"),
    ("snippet", "snippet"),
    ("propagated", "propagated"),
)


def _evidence_moment(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value)


def evidence_csv_row(row: Mapping[str, object]) -> list[str]:
    raw = row.get("evidence")
    evidence: Mapping[str, object] = raw if isinstance(raw, Mapping) else {}
    country_iso = row.get("country_iso")
    flat: dict[str, object] = {
        "repo_id": row.get("repo_id"),
        "full_name": row.get("full_name"),
        "agent": row.get("agent"),
        "family_id": row.get("family_id"),
        "family_name": row.get("family_name"),
        "observed_as": row.get("observed_as"),
        "variant": row.get("variant"),
        "rule_id": row.get("rule_id"),
        "rule_lifecycle": row.get("rule_lifecycle"),
        "evidence_semantics": row.get("evidence_semantics"),
        "channel": row.get("channel"),
        "forge": row.get("forge"),
        "role": row.get("role"),
        "confidence": row.get("confidence"),
        "provenance_ref": row.get("provenance_ref"),
        "is_current": row.get("is_current"),
        "is_historical": row.get("is_historical"),
        "explanatory_note": row.get("explanatory_note"),
        "country_iso": country_iso,
        "country": country_name(country_iso if isinstance(country_iso, str) else None),
    }
    eligibility = row.get("metric_eligibility")
    if isinstance(eligibility, Mapping):
        flat.update(
            {
                "repository_presence_eligible": eligibility.get("repository_presence"),
                "current_presence_eligible": eligibility.get("current_presence"),
                "activity_eligible": eligibility.get("activity"),
                "authorship_eligible": eligibility.get("authorship"),
                "generated_code_eligible": eligibility.get("generated_code"),
                "current_ratio_eligible": eligibility.get("current_commit_ratio"),
                "historical_attribution_eligible": eligibility.get("historical_attribution"),
            }
        )
    for key, name in _FLAT_EVIDENCE_KEYS:
        if key in evidence:
            flat[name] = evidence[key]
    if "login" in evidence:
        flat["login"] = evidence["login"]
    elif "author" in evidence:
        flat["login"] = evidence["author"]
    if "field" in evidence:
        flat["identity_field"] = evidence["field"]
    cells = []
    for name in EVIDENCE_CSV_HEADER:
        if name == "detected_at":
            cells.append(_evidence_moment(row.get("detected_at")))
        elif name == "evidence_json":
            cells.append(json.dumps(evidence, sort_keys=True))
        else:
            cells.append(_csv_cell(flat.get(name)))
    return cells


def _write_detections(path: Path, rows: Iterable[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(EVIDENCE_CSV_HEADER)
        for row in rows:
            writer.writerow(evidence_csv_row(row))


_REPO_ROOT = Path(__file__).resolve().parents[2]


@functools.cache
def code_version() -> dict[str, object]:
    """The gitcorpus commit this process runs (roadmap R10).

    ``GITCORPUS_CODE_VERSION`` pins it for installs without a git checkout.
    ``dirty`` is true when files under ``src``, ``scripts`` or ``packs`` differ
    from the commit (untracked ones included), so a result can never silently
    claim a clean version. Taken once, when this module loads, so a checkout made
    while the server runs cannot relabel the code that is actually running.
    """
    pinned = os.environ.get("GITCORPUS_CODE_VERSION")
    if pinned:
        return {"commit": pinned, "dirty": None}
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
        status = subprocess.run(
            # Untracked files count: a new module under src/ changes what runs.
            [
                "git",
                "status",
                "--porcelain",
                "--",
                "src",
                "scripts",
                "packs",
                # Labelling sheets are data written next to the packs, not code.
                ":(exclude)packs/validation",
            ],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "dirty": None}
    return {"commit": commit or None, "dirty": bool(status.strip())}


_CODE_VERSION_AT_IMPORT = code_version()


def _with_code_version(summary: dict | None) -> dict | None:
    if not isinstance(summary, dict):
        return summary
    return {**summary, "code_version": code_version()}


def _write_bundle(run: dict, payload: RunPayload, runs_root: str) -> str:
    directory = Path(runs_root) / run["filter_hash"] / str(run["id"])
    directory.mkdir(parents=True, exist_ok=True)
    bundle = {
        "filter": run["filter_spec"],
        "filter_hash": run["filter_hash"],
        "run_id": run["id"],
        "ran_at": datetime.now(UTC).isoformat(),
        "code_version": code_version(),
        "api_version": run["api_version"],
        "total_count": payload.total_count,
        "fetched": payload.fetched,
        "incomplete": payload.incomplete,
        "items": [_bundle_item(item) for item in payload.items],
        "field_stats": payload.field_stats,
        "timings": payload.timings,
    }
    with (directory / "bundle.json").open("w", encoding="utf-8") as handle:
        json.dump(bundle, handle, ensure_ascii=False, indent=2)
    _write_corpus(directory / "corpus.csv", payload.items)
    if payload.detections:
        _write_detections(directory / "detections.csv", payload.detections)
    elif payload.detections_source is not None:
        _write_detections(directory / "detections.csv", payload.detections_source())
    return f"{directory.as_posix()}/"


class ProgressReporter:
    """Throttled writer of the live progress columns on the runs row."""

    def __init__(self, engine: Engine, run_id: int, *, min_interval: float = 1.0) -> None:
        self._engine = engine
        self._run_id = run_id
        self._min_interval = min_interval
        self._last_write = 0.0
        self._last_phase = ""

    def update(
        self,
        phase: str,
        done: int,
        total: int | None,
        counters: Mapping[str, int],
        *,
        force: bool = False,
    ) -> None:
        now = time.monotonic()
        if not force and phase == self._last_phase and now - self._last_write < self._min_interval:
            return
        phase_changed = phase != self._last_phase
        self._last_write = now
        self._last_phase = phase
        values: dict[str, object] = {
            "progress_phase": phase,
            "progress_done": int(done),
            "progress_total": total,
            "progress_updated_at": func.now(),
        }
        if phase_changed:
            values["progress_started_at"] = func.now()
        for name in ("total_count", "fetched", "updated", "unchanged", "skipped"):
            value = counters.get(name)
            if isinstance(value, int):
                values[name] = value
        with self._engine.begin() as connection:
            connection.execute(update(Runs).where(Runs.id == self._run_id).values(**values))


def execute_run(
    engine: Engine,
    run_id: int,
    *,
    runner: Runner | None = None,
    runs_root: str = "runs",
    cancel: threading.Event | None = None,
) -> None:
    cancel = cancel if cancel is not None else threading.Event()
    reporter = ProgressReporter(engine, run_id)
    with engine.begin() as connection:
        run = connection.execute(select(Runs).where(Runs.id == run_id)).mappings().one_or_none()
        if run is None:
            raise KeyError(run_id)
        if cancel.is_set():
            connection.execute(
                update(Runs)
                .where(Runs.id == run_id)
                .values(
                    status="cancelled",
                    error=None,
                    finished_at=func.now(),
                    progress_phase=None,
                    progress_done=None,
                    progress_total=None,
                    progress_started_at=None,
                )
            )
            return
        connection.execute(
            update(Runs)
            .where(Runs.id == run_id)
            .values(
                status="running",
                started_at=func.now(),
                error=None,
                progress_phase="starting",
                progress_done=0,
                progress_total=None,
            )
        )
    cancel_token = cancellation.bind(cancel.is_set)
    progress_token = progress.bind(reporter.update)
    try:
        payload = (runner or _default_runner)(run_id, run["filter_spec"])
        cancellation.check()
        reporter.update("writing", 0, len(payload.items), {}, force=True)
        snapshot_started = time.perf_counter()
        _snapshot_items(
            engine,
            run_id,
            payload.items,
            on_progress=lambda done, total: reporter.update(
                "writing", done, total, {}, force=False
            ),
        )
        payload.timings["snapshot"] = time.perf_counter() - snapshot_started
        bundle_dir = _write_bundle(run, payload, runs_root)
        with engine.begin() as connection:
            connection.execute(
                update(Runs)
                .where(Runs.id == run_id)
                .values(
                    status="partial" if payload.incomplete else "done",
                    total_count=payload.total_count,
                    fetched=payload.fetched if payload.fetched is not None else len(payload.items),
                    inserted=len(payload.items),
                    updated=payload.updated or 0,
                    unchanged=payload.unchanged or 0,
                    skipped=payload.skipped or 0,
                    incomplete_shards=1 if payload.incomplete else 0,
                    bundle_dir=bundle_dir,
                    result_summary=_with_code_version(
                        {**(payload.result_summary or {}), "warnings": list(payload.warnings)}
                        if payload.warnings
                        else payload.result_summary
                    ),
                    finished_at=func.now(),
                    error=None,
                    progress_phase=None,
                    progress_done=None,
                    progress_total=None,
                    progress_started_at=None,
                )
            )
        if run["kind"] == "detect":
            try:
                from serve.analysis import refresh_analysis_snapshot

                refresh_analysis_snapshot(engine, run_id)
            except Exception:
                # This cache is a rebuildable read optimization. Never turn a
                # valid detection into a failed run when its projection fails.
                logger.exception("analysis snapshot build failed for detection run %s", run_id)
    except RunCancelled:
        with engine.begin() as connection:
            connection.execute(
                update(Runs)
                .where(Runs.id == run_id)
                .values(
                    status="cancelled",
                    error=None,
                    finished_at=func.now(),
                    progress_phase=None,
                    progress_done=None,
                    progress_total=None,
                    progress_started_at=None,
                )
            )
    except Exception as exc:
        with engine.begin() as connection:
            connection.execute(
                update(Runs)
                .where(Runs.id == run_id)
                .values(
                    status="failed",
                    error=_error_message(exc),
                    finished_at=func.now(),
                    progress_phase=None,
                    progress_done=None,
                    progress_total=None,
                    progress_started_at=None,
                )
            )
    finally:
        progress.reset(progress_token)
        cancellation.reset(cancel_token)


def recover_orphaned_runs(engine: Engine) -> int:
    with engine.begin() as connection:
        result = connection.execute(
            update(Runs)
            .where(Runs.status.in_(("queued", "running")))
            .values(
                status="failed",
                error="orphaned: process restarted",
                finished_at=func.now(),
                progress_phase=None,
                progress_done=None,
                progress_total=None,
                progress_started_at=None,
            )
        )
    return int(result.rowcount or 0)


_KEPT_REPOS = "SELECT repo_id FROM detection_checkpoints WHERE run_id = :run_id AND clean"


def reset_run_artifacts(engine: Engine, run_id: int, *, keep_finished: bool = False) -> None:
    """Clear a run's results before it re-runs.

    ``keep_finished`` (detection resume) keeps every repository with a clean
    checkpoint, its run item, evidence and facets, so the re-run only scans
    the repositories that failed, came back partial, or never ran. Anything
    without a clean checkpoint is cleared exactly as a full reset would.
    """
    with engine.begin() as connection:
        keep = (
            keep_finished
            and connection.scalar(text("SELECT to_regclass('detection_checkpoints')")) is not None
        )
        scope = f" AND repo_id NOT IN ({_KEPT_REPOS})" if keep else ""
        connection.execute(
            text(f"DELETE FROM run_items WHERE run_id = :run_id{scope}"), {"run_id": run_id}
        )
        for table in ("detection_evidence", "detection_repo_filters", "detection_checkpoints"):
            if connection.scalar(text(f"SELECT to_regclass('{table}')")) is not None:
                connection.execute(
                    text(f"DELETE FROM {table} WHERE run_id = :run_id{scope}"),
                    {"run_id": run_id},
                )
        if connection.scalar(text("SELECT to_regclass('analysis_snapshots')")) is not None:
            connection.execute(
                text("DELETE FROM analysis_snapshots WHERE run_id = :run_id"),
                {"run_id": run_id},
            )


class RunExecutor:
    def __init__(
        self,
        engine: Engine,
        *,
        runner: Runner | None = None,
        runs_root: str = "runs",
    ):
        self._engine = engine
        self._runner = runner
        self._runs_root = runs_root
        self._queue: queue.PriorityQueue[tuple[int, int, Callable[[], object], Future]] = (
            queue.PriorityQueue()
        )
        self._sequence = itertools.count()
        self._idle = threading.Event()
        self._idle.set()
        self._futures: dict[int, Future] = {}
        self._cancel_events: dict[int, threading.Event] = {}
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    def submit(self, run_id: int, runner: Runner | None = None) -> Future:
        future: Future = Future()
        with self._lock:
            done = [key for key, value in self._futures.items() if value.done()]
            for key in done:
                del self._futures[key]
            self._futures[run_id] = future
            cancel = self._cancel_events.get(run_id)
            if cancel is None or not cancel.is_set():
                cancel = threading.Event()
            self._cancel_events[run_id] = cancel

        def job() -> None:
            execute_run(
                self._engine,
                run_id,
                runner=runner or self._runner,
                runs_root=self._runs_root,
                cancel=cancel,
            )

        self._enqueue(1, job, future)
        return future

    def request_cancel(self, run_id: int) -> bool:
        with self._lock:
            event = self._cancel_events.setdefault(run_id, threading.Event())
            event.set()
        return True

    def is_cancelled(self, run_id: int) -> bool:
        with self._lock:
            event = self._cancel_events.get(run_id)
        return event is not None and event.is_set()

    def submit_call(self, func: Callable[[], object]) -> Future:
        future: Future = Future()
        self._enqueue(0, func, future)
        return future

    def _enqueue(self, priority: int, job: Callable[[], object], future: Future) -> None:
        with self._lock:
            self._idle.clear()
            self._queue.put((priority, next(self._sequence), job, future))

    def wait_for(self, run_id: int, timeout: float | None = None) -> bool:
        with self._lock:
            future = self._futures.get(run_id)
        if future is None:
            return False
        try:
            future.result(timeout=timeout)
        except TimeoutError:
            return False
        except Exception:
            return True
        return True

    def wait(self, timeout: float | None = None) -> bool:
        return self._idle.wait(timeout) and self._queue.unfinished_tasks == 0

    def _work(self) -> None:
        while True:
            _priority, _sequence, job, future = self._queue.get()
            try:
                result = job()
                if not future.done():
                    future.set_result(result)
            except Exception as exc:
                if not future.done():
                    future.set_exception(exc)
            finally:
                self._queue.task_done()
                with self._lock:
                    if self._queue.unfinished_tasks == 0:
                        self._idle.set()
