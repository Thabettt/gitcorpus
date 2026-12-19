from __future__ import annotations

import json
import multiprocessing
import os
import queue
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

import detect.phase_metrics as phase_metrics
import detect.repo_walk as repo_walk
from detect.breaker import local_values
from detect.channels import ChannelResult
from detect.git_orchestrator import (
    _LOW_DISK_MARKER,
    Admission,
    GitScanConfig,
    _admit,
    _failure_message,
    _kill_tree,
    _offline_refs,
    _remove_tree,
    _run_git_detection_processes,
    _scan_one,
    _scan_worker_main,
    pr_gate_permits_from_env,
    run_git_detection,
)
from detect.gitio import GitError, GitRepo, RemoteRefs, RemoteRefsUnavailable
from detect.orchestrator import DetectOptions, _failed_scan
from detect.packs import Pack, Pattern, freeze_pack
from enrich.cloner import MARKER_NAME
from lib import cancellation
from lib.cancellation import RunCancelled
from serve.executor import create_run

FAKE_DEST = Path(tempfile.gettempdir(), f"gitcorpus-fake-repo-{os.getpid()}")


class FakeRepo(GitRepo):
    """GitRepo whose git() answers from a canned handler.

    The dest is an absolute placeholder with no git directory: HEAD resolution
    and walk sessions must degrade to the canned handler instead of the test's
    cwd, with no dependence on the cwd the suite runs from.
    """

    def __init__(self, handler):
        super().__init__(FAKE_DEST)
        self._handler = handler
        self.calls: list[tuple[str, ...]] = []

    def git(self, *args: str, timeout: float | None = None, stdin=None, env_extra=None) -> str:
        self.calls.append(args)
        result = self._handler(args)
        if result is None:
            raise GitError(list(args), 128, "fake")
        return result

    def read_blobs(self, paths):
        self.calls.append(("read_blobs", *paths))
        return {path: self._handler(("show", f"HEAD:{path}")) for path in paths}


def happy_handler(args):
    if args[0] == "ls-tree":
        return f"100644 blob {'a' * 40}\tCLAUDE.md\n"
    if args[0] == "show":
        return "# guidance\n"
    if args[0] == "log":
        return _LOG
    if args[0] == "fetch":
        return ""
    return None


PACK = Pack(
    version="v1",
    agents={"Claude Code": "https://claude.com"},
    authors=(Pattern(r"noreply@anthropic\.com", "Claude Code"),),
    files=(Pattern(r"CLAUDE\.md", "Claude Code"),),
    branches=(Pattern("claude/", "Claude Code"),),
    labels=(),
    bots=(),
    generic_weights={},
    exclusions=frozenset(),
)

_LOG = (
    "a1\x1fClaude\x1fnoreply@anthropic.com\x1fClaude\x1fnoreply@anthropic.com"
    "\x1f2026-01-02T00:00:00+00:00\x1ffeat: claude work\n\n"
    "Co-authored-by: Claude <noreply@anthropic.com>\x1e"
)


def seed_source(engine) -> int:
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO owners (id, login, type) VALUES (1, 'octo', 'User')"))
        connection.execute(
            text(
                "INSERT INTO repos (id, node_id, full_name, owner_id, name, visibility)"
                " VALUES (1, 'n1', 'octo/one', 1, 'one', 'public'),"
                " (2, 'n2', 'octo/two', 1, 'two', 'public')"
            )
        )
    source_id = create_run(engine, {"q": "language:rust"}, api_version="2022-11-28")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO run_items (run_id, repo_id, full_name, stargazers)"
                " VALUES (:run, 1, 'octo/one', 10), (:run, 2, 'octo/two', 5)"
            ),
            {"run": source_id},
        )
    freeze_pack(engine, PACK)
    return source_id


def make_spec(source_id: int, channels: frozenset[str], **overrides) -> DetectOptions:
    return DetectOptions(
        source_run_id=source_id,
        agents=None,
        channels=channels,
        **{"source": "git", "pack_version": "v1", **overrides},
    )


def test_run_git_detection_records_evidence_and_summary(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )

    def clone(full_name: str, dest: Path) -> None:
        if full_name == "octo/two":
            raise RuntimeError("clone failed")
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    config = GitScanConfig(depth=100, keep=False, scan_root=str(tmp_path / "clones"), workers=1)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file", "commit_trailer", "branch", "label"})),
        PACK,
        config=config,
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )

    assert payload.result_summary["repos_scanned"] == 2
    assert payload.result_summary["repos_unavailable"] == 1
    assert payload.result_summary["source"] == "git"
    assert payload.result_summary["skipped_channels"] == ["label"]
    assert payload.incomplete is True
    assert payload.items[0].detection["agents"] == ["Claude Code"]
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT channel, agent FROM detection_evidence WHERE run_id = :run ORDER BY channel"
            ),
            {"run": detect_run},
        ).all()
    assert ("file", "Claude Code") in rows
    assert ("commit_trailer", "Claude Code") in rows
    assert not (tmp_path / "clones" / f"detect-{detect_run}").exists()


def test_run_git_detection_passes_full_name_into_the_repo_factory(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    made: list[tuple[str, str | None]] = []

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    def factory(dest: Path, full_name: str | None = None):
        made.append((dest.name, full_name))
        return FakeRepo(happy_handler)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(depth=100, keep=False, scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=clone,
        repo_factory=factory,
    )
    assert sorted(made) == [("octo__one", "octo/one"), ("octo__two", "octo/two")]


def test_run_git_detection_keep_retains_scan_dir(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    config = GitScanConfig(depth=100, keep=True, scan_root=str(tmp_path / "clones"), workers=1)
    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=config,
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert (tmp_path / "clones" / f"detect-{detect_run}").exists()


def test_run_git_detection_keep_reuses_marked_clones_on_rerun(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    clones: list[str] = []

    def clone(full_name: str, dest: Path) -> None:
        clones.append(full_name)
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    config = GitScanConfig(depth=100, keep=True, scan_root=str(tmp_path / "clones"), workers=1)
    spec = make_spec(source_id, frozenset({"file"}))
    run_git_detection(
        engine,
        detect_run,
        spec,
        PACK,
        config=config,
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    run_dir = tmp_path / "clones" / f"detect-{detect_run}"
    assert sorted(clones) == ["octo/one", "octo/two"]
    assert (run_dir / "octo__one" / MARKER_NAME).exists()
    assert (run_dir / "octo__two" / MARKER_NAME).exists()

    clones.clear()
    run_git_detection(
        engine,
        detect_run,
        spec,
        PACK,
        config=config,
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert clones == []


def test_run_git_detection_resolves_the_default_relative_scan_root(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    dests: list[Path] = []

    def clone(full_name: str, dest: Path) -> None:
        dests.append(dest)
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    monkeypatch.chdir(tmp_path)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(workers=1),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert dests
    assert all(dest.is_absolute() for dest in dests)
    assert dests[0] == tmp_path / "clones" / f"detect-{detect_run}" / "octo__one"
    assert payload.result_summary["repos_scanned"] == 2
    assert not (tmp_path / "clones" / f"detect-{detect_run}").exists()


def test_run_git_detection_retries_a_failed_clone(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    attempts: list[str] = []

    def clone(full_name: str, dest: Path) -> None:
        attempts.append(full_name)
        if full_name == "octo/two" and attempts.count("octo/two") == 1:
            raise GitError(["git", "clone"], 128, "fatal: connection reset")
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1, retry_delay=0.0),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert attempts.count("octo/two") == 2
    assert payload.result_summary["repos_unavailable"] == 0
    assert payload.incomplete is False


def test_run_git_detection_stops_before_scanning_when_the_disk_reserve_is_hit(
    clean_db, tmp_path, monkeypatch
):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    clones: list[str] = []

    def clone(full_name: str, dest: Path) -> None:
        clones.append(full_name)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10.0)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert clones == []
    assert payload.items == []
    assert payload.incomplete is True
    assert payload.result_summary["repos_scanned"] == 0
    assert any("low disk" in warning for warning in payload.warnings)


def test_run_git_detection_stops_scheduling_when_disk_drops_mid_run(
    clean_db, tmp_path, monkeypatch
):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    readings: list[int] = []

    def free(path) -> float:
        readings.append(1)
        return 10_000.0 if len(readings) == 1 else 10.0

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", free)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert payload.result_summary["repos_scanned"] == 1
    assert payload.incomplete is True
    assert any("low disk" in warning for warning in payload.warnings)
    assert len(readings) >= 2


def test_run_git_detection_checkpoints_run_items_per_repo(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file", "commit_trailer"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT repo_id, full_name, detection FROM run_items"
                    " WHERE run_id = :run ORDER BY repo_id"
                ),
                {"run": detect_run},
            )
            .mappings()
            .all()
        )
    assert [row["repo_id"] for row in rows] == [1, 2]
    assert rows[0]["detection"]["agents"] == ["Claude Code"]


def test_cancelled_git_detection_leaves_checkpointed_items(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    def repo_factory(dest: Path, full_name: str | None = None):
        if dest.name == "octo__two":
            raise RunCancelled()
        return FakeRepo(happy_handler)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    with pytest.raises(RunCancelled):
        run_git_detection(
            engine,
            detect_run,
            make_spec(source_id, frozenset({"file"})),
            PACK,
            config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
            clone_fn=clone,
            repo_factory=repo_factory,
        )
    with engine.connect() as connection:
        names = (
            connection.execute(
                text("SELECT full_name FROM run_items WHERE run_id = :run ORDER BY repo_id"),
                {"run": detect_run},
            )
            .scalars()
            .all()
        )
    assert names == ["octo/one"]
    # Cancellation skips the final sweep so the stop lands immediately; the
    # leftovers are reclaimed by the console's flush action.
    assert (tmp_path / "clones" / f"detect-{detect_run}").exists()


needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _make_local_repo(dest: Path) -> None:
    dest.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
    (dest / "CLAUDE.md").write_text("# guidance\n", encoding="utf-8")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Jane",
        "GIT_AUTHOR_EMAIL": "jane@example.com",
        "GIT_COMMITTER_NAME": "Jane",
        "GIT_COMMITTER_EMAIL": "jane@example.com",
    }
    subprocess.run(["git", "add", "."], cwd=dest, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", "feat: x"], cwd=dest, check=True, env=env)
    (dest / MARKER_NAME).write_text("", encoding="utf-8")


@needs_git
def test_run_git_detection_spreads_workers_over_processes(clean_db, tmp_path):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    run_dir = tmp_path / "clones" / f"detect-{detect_run}"
    _make_local_repo(run_dir / "octo__one")
    _make_local_repo(run_dir / "octo__two")
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file", "commit_trailer"})),
        PACK,
        config=GitScanConfig(
            scan_root=str(tmp_path / "clones"),
            keep=True,
            workers=4,
            processes=2,
        ),
        admission_probe=_offline_refs,
    )
    assert payload.result_summary["repos_scanned"] == 2
    assert payload.result_summary["repos_unavailable"] == 0
    assert all(item.detection["agents"] == ["Claude Code"] for item in payload.items)
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT count(*) FROM detection_evidence WHERE run_id = :run"),
            {"run": detect_run},
        ).scalar()
    assert rows == 2
    assert (run_dir / "octo__one" / MARKER_NAME).exists()


def test_run_git_detection_reads_the_commit_window_once_per_repo(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    log_calls: list[int] = []

    def handler(args):
        if args[0] == "log":
            log_calls.append(1)
        return happy_handler(args)

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"author", "branch"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(handler),
    )
    assert len(log_calls) == 2  # one per repo, shared by history and branch


def test_run_git_detection_passes_scan_knobs_to_the_pr_channel(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    captured: dict[str, object] = {}

    def fake_pr(
        repo,
        pack,
        agents,
        *,
        depth,
        attempts,
        retry_delay,
        gate,
        refs,
        gate_reserved,
        session=None,
        pr_limit=None,
        fetch_depth=None,
    ):
        captured.update(
            depth=depth,
            attempts=attempts,
            retry_delay=retry_delay,
            gate=gate,
            fetch_depth=fetch_depth,
        )
        return ChannelResult(status="ok")

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    monkeypatch.setattr("detect.git_orchestrator.detect_pr_commits_local", fake_pr)
    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"pr_metadata"})),
        PACK,
        config=GitScanConfig(
            scan_root=str(tmp_path / "clones"),
            workers=1,
            attempts=2,
            retry_delay=0.5,
        ),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert captured == {
        "depth": 100,
        "attempts": 2,
        "retry_delay": 0.5,
        "gate": None,
        "fetch_depth": 100,
    }


def test_run_git_detection_single_process_path_forwards_no_pr_gate(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    gates: list[object] = []

    def fake_pr(
        repo,
        pack,
        agents,
        *,
        depth,
        attempts,
        retry_delay,
        gate,
        refs,
        gate_reserved,
        session=None,
        pr_limit=None,
        fetch_depth=None,
    ):
        gates.append(gate)
        return ChannelResult(status="ok")

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    monkeypatch.setattr("detect.git_orchestrator.detect_pr_commits_local", fake_pr)
    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"pr_metadata"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert gates == [None, None]


def test_remove_tree_retries_after_a_transient_failure(tmp_path, monkeypatch):
    target = tmp_path / "run"
    target.mkdir()
    (target / "pack").write_text("x", encoding="utf-8")
    real = shutil.rmtree
    calls: list[Path] = []

    def flaky(path, *args, **kwargs):
        calls.append(Path(path))
        if len(calls) == 1:
            return
        real(path, *args, **kwargs)

    monkeypatch.setattr("detect.git_orchestrator.shutil.rmtree", flaky)
    monkeypatch.setattr("detect.git_orchestrator.time.sleep", lambda _: None)
    _remove_tree(target)
    assert len(calls) == 2
    assert not target.exists()


def test_remove_tree_deletes_a_real_directory(tmp_path):
    target = tmp_path / "run"
    (target / "a" / "b").mkdir(parents=True)
    (target / "a" / "b" / "file").write_text("x", encoding="utf-8")
    _remove_tree(target)
    assert not target.exists()


def test_remove_tree_deletes_read_only_files(tmp_path):
    # Git for Windows marks pack files read-only, which turned the previous
    # ignore_errors=True sweep into a silent no-op.
    target = tmp_path / "run"
    pack_dir = target / ".git" / "objects" / "pack"
    pack_dir.mkdir(parents=True)
    pack = pack_dir / "x.pack"
    pack.write_text("pack", encoding="utf-8")
    os.chmod(pack, stat.S_IREAD)
    (target / "nested").mkdir()
    (target / "nested" / "keep.txt").write_text("x", encoding="utf-8")
    _remove_tree(target)
    assert not target.exists()


def test_remove_tree_returns_immediately_for_a_missing_path(tmp_path, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("detect.git_orchestrator.time.sleep", sleeps.append)
    _remove_tree(tmp_path / "missing")
    assert sleeps == []


class FakeWorker:
    """Worker double exposing the pid/terminate surface _kill_tree touches."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.terminated = False

    def terminate(self) -> None:
        self.terminated = True


def test_kill_tree_uses_taskkill_on_windows(monkeypatch):
    calls: list[tuple[tuple[str, ...], dict]] = []

    def fake_run(argv, **kwargs):
        calls.append((tuple(argv), kwargs))

    monkeypatch.setattr("detect.git_orchestrator.subprocess.run", fake_run)
    monkeypatch.setattr("detect.git_orchestrator.os.name", "nt")
    worker = FakeWorker(4321)
    _kill_tree(worker)
    assert [argv for argv, _kwargs in calls] == [("taskkill", "/F", "/T", "/PID", "4321")]
    assert not worker.terminated


def test_kill_tree_swallows_taskkill_errors(monkeypatch):
    def failing_run(argv, **kwargs):
        raise OSError("taskkill vanished")

    monkeypatch.setattr("detect.git_orchestrator.subprocess.run", failing_run)
    monkeypatch.setattr("detect.git_orchestrator.os.name", "nt")
    _kill_tree(FakeWorker(4321))


def test_kill_tree_terminates_the_process_off_windows(monkeypatch):
    def forbidden_run(argv, **kwargs):
        raise AssertionError("taskkill must not run off Windows")

    monkeypatch.setattr("detect.git_orchestrator.subprocess.run", forbidden_run)
    monkeypatch.setattr("detect.git_orchestrator.os.name", "posix")
    worker = FakeWorker(4321)
    _kill_tree(worker)
    assert worker.terminated


def test_run_git_detection_cancel_reaches_scan_workers(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    seen_cancel = threading.Event()

    class CancellableRepo(FakeRepo):
        def git(self, *args: str, timeout: float | None = None, stdin=None, env_extra=None) -> str:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                try:
                    cancellation.check()
                except RunCancelled:
                    seen_cancel.set()
                    raise
                time.sleep(0.01)
            raise AssertionError("scan worker never observed the cancellation binding")

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    cancel = threading.Event()
    token = cancellation.bind(cancel.is_set)
    timer = threading.Timer(0.2, cancel.set)
    timer.start()
    try:
        with pytest.raises(RunCancelled):
            run_git_detection(
                engine,
                detect_run,
                make_spec(source_id, frozenset({"file"})),
                PACK,
                config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
                clone_fn=clone,
                repo_factory=lambda dest, full_name=None: CancellableRepo(happy_handler),
            )
    finally:
        timer.cancel()
        cancellation.reset(token)
    assert seen_cancel.is_set()


def test_run_git_detection_cancel_returns_promptly_with_wedged_scans(
    clean_db, tmp_path, monkeypatch
):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    release = threading.Event()
    started = threading.Event()

    class WedgedRepo(FakeRepo):
        def git(self, *args: str, timeout: float | None = None, stdin=None, env_extra=None) -> str:
            started.set()
            release.wait()
            return happy_handler(args)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    cancel = threading.Event()
    outcome: list[object] = []

    def drive() -> None:
        token = cancellation.bind(cancel.is_set)
        try:
            run_git_detection(
                engine,
                detect_run,
                make_spec(source_id, frozenset({"file"})),
                PACK,
                config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
                clone_fn=clone,
                repo_factory=lambda dest, full_name=None: WedgedRepo(happy_handler),
            )
            outcome.append(None)
        except BaseException as exc:
            outcome.append(exc)
        finally:
            cancellation.reset(token)

    thread = threading.Thread(target=drive)
    thread.start()
    try:
        assert started.wait(timeout=5)
        time.sleep(0.1)
        cancel.set()
        thread.join(timeout=3)
        assert not thread.is_alive()
        assert outcome and isinstance(outcome[0], RunCancelled)
    finally:
        release.set()
        thread.join(timeout=5)


def test_dead_repo_fails_fast_without_retries(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine, {"kind": "detect"}, api_version="2022-11-28", kind="detect", source_run_id=source_id
    )
    attempts: list[str] = []

    def clone(full_name: str, dest: Path) -> None:
        attempts.append(full_name)
        if full_name == "octo/two":
            raise GitError(
                ["git", "clone"],
                128,
                "fatal: repository 'https://github.com/octo/two/' not found",
            )
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1, retry_delay=0.0),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert attempts.count("octo/two") == 1  # dead class: no inline retries
    failed = [item for item in payload.items if item.full_name == "octo/two"]
    assert failed and failed[0].detection["failure_class"] == "dead"
    assert payload.result_summary["repos_unavailable"] == 1


def test_transient_failure_gets_one_post_sweep_retry(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine, {"kind": "detect"}, api_version="2022-11-28", kind="detect", source_run_id=source_id
    )
    attempts: list[str] = []

    def clone(full_name: str, dest: Path) -> None:
        attempts.append(full_name)
        if full_name == "octo/two" and attempts.count("octo/two") == 1:
            raise GitError(
                ["git", "clone"],
                128,
                "fatal: unable to access 'x': Could not resolve host: github.com",
            )
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(
            scan_root=str(tmp_path / "clones"), workers=1, attempts=1, retry_delay=0.0
        ),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert attempts.count("octo/two") == 2  # first try + retry wave
    assert payload.result_summary["repos_unavailable"] == 0


def test_unavailable_repos_listed_with_reasons(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine, {"kind": "detect"}, api_version="2022-11-28", kind="detect", source_run_id=source_id
    )

    def clone(full_name: str, dest: Path) -> None:
        if full_name == "octo/two":
            raise RuntimeError("clone failed")
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(
            scan_root=str(tmp_path / "clones"), workers=1, attempts=1, retry_delay=0.0
        ),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert payload.result_summary["unavailable_repos"] == [
        {"full_name": "octo/two", "reason": "fatal"}
    ]
    assert payload.result_summary["unavailable_reasons"] == {"fatal": 1}


def test_per_repo_deletion_does_not_block_the_parent(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine, {"kind": "detect"}, api_version="2022-11-28", kind="detect", source_run_id=source_id
    )
    removed: list[str] = []

    def tracking_remove(path):
        removed.append(str(path))
        _remove_tree(path)

    monkeypatch.setattr("detect.git_orchestrator._remove_tree", tracking_remove)
    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert len(removed) >= 3  # two per-repo dirs plus the final run-dir sweep


def test_run_git_detection_records_compact_repo_filter_facets(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine, {"kind": "detect"}, api_version="2022-11-28", kind="detect", source_run_id=source_id
    )

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    config = GitScanConfig(depth=100, keep=False, scan_root=str(tmp_path / "clones"), workers=1)
    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file", "commit_trailer", "branch"})),
        PACK,
        config=config,
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    with engine.connect() as connection:
        facets = set(
            connection.execute(
                text(
                    "SELECT repo_id, agent, channel FROM detection_repo_filters WHERE run_id = :run"
                ),
                {"run": detect_run},
            ).all()
        )
        expected = set(
            connection.execute(
                text(
                    "SELECT DISTINCT repo_id, agent, channel FROM detection_evidence"
                    " WHERE run_id = :run"
                ),
                {"run": detect_run},
            ).all()
        )
    assert facets == expected
    assert facets


def test_run_git_detection_streams_detections_from_the_database(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )

    def clone(full_name: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    config = GitScanConfig(depth=100, keep=False, scan_root=str(tmp_path / "clones"), workers=1)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file", "commit_trailer", "branch"})),
        PACK,
        config=config,
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )

    assert payload.detections == []
    assert payload.detections_source is not None
    streamed = list(payload.detections_source())
    with engine.connect() as connection:
        expected = connection.execute(
            text("SELECT count(*) FROM detection_evidence WHERE run_id = :run"),
            {"run": detect_run},
        ).scalar_one()
    assert len(streamed) == expected > 0
    assert {row["full_name"] for row in streamed} == {"octo/one", "octo/two"}
    sample = streamed[0]
    assert set(sample) == {
        "full_name",
        "repo_id",
        "agent",
        "channel",
        "evidence",
        "pack_version",
        "run_id",
        "detected_at",
        "family_id",
        "family_name",
        "observed_as",
        "variant",
        "rule_id",
        "rule_lifecycle",
        "evidence_semantics",
        "forge",
        "role",
        "confidence",
        "provenance_ref",
        "is_current",
        "is_historical",
        "metric_eligibility",
        "explanatory_note",
    }
    assert isinstance(sample["evidence"], dict)
    assert sample["run_id"] == detect_run
    assert sample["detected_at"] is not None
    assert payload.items[0].detection["agents"] == ["Claude Code"]


class AdmissionGate:
    """Gate double recording non-blocking probes and permits held."""

    def __init__(self, grants: bool = True) -> None:
        self.grants = grants
        self.acquires = 0
        self.releases = 0
        self.held = 0

    def acquire(self, *, timeout: float | None = None) -> bool:
        self.acquires += 1
        if not self.grants:
            return False
        self.held += 1
        return True

    def release(self) -> None:
        self.releases += 1
        self.held -= 1


def _candidate(name: str, repo_id: int = 1) -> dict:
    return {"full_name": name, "repo_id": repo_id, "stargazers": 10}


def _refs(count: int) -> RemoteRefs:
    return RemoteRefs(pr_refs={number: f"sha{number}" for number in range(count)}, head_refs={})


def _probe(mapping):
    def probe(full_name: str) -> RemoteRefs:
        outcome = mapping[full_name]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return probe


def test_admit_skips_a_dead_repo_without_an_admission():
    pending = deque([_candidate("octo/gone")])
    dead_error = GitError(["ls-refs"], 128, "remote: Repository not found.")
    emitted: list = []

    admission = _admit(pending, _probe({"octo/gone": dead_error}), AdmissionGate(), emitted.append)

    assert admission is None
    assert len(emitted) == 1
    dead = emitted[0]
    assert dead.repo_id == 1
    assert dead.full_name == "octo/gone"
    assert dead.document["failure_class"] == "dead"
    assert dead.document["unavailable"] is True
    assert _failure_message(dead).startswith("octo/gone: GitError:")
    assert not pending


def test_admit_passes_a_transient_probe_failure_through_without_refs():
    probe = _probe({"octo/one": RemoteRefsUnavailable("ls-refs failed")})
    gate = AdmissionGate()

    admission = _admit(deque([_candidate("octo/one")]), probe, gate)

    assert admission == Admission(_candidate("octo/one"), None, False)
    assert (gate.acquires, gate.releases) == (0, 0)


def test_admit_passes_a_retryable_git_error_through_without_refs():
    probe = _probe({"octo/one": GitError(["ls-refs"], 128, "fatal: connection reset")})
    gate = AdmissionGate()

    admission = _admit(deque([_candidate("octo/one")]), probe, gate)

    assert admission == Admission(_candidate("octo/one"), None, False)
    assert (gate.acquires, gate.releases) == (0, 0)


def test_admit_requeues_a_monster_and_pops_the_tail():
    monster = _candidate("octo/monster")
    tail = _candidate("octo/tail", repo_id=2)
    pending = deque([monster, tail])
    gate = AdmissionGate(grants=False)

    admission = _admit(pending, _probe({"octo/monster": _refs(501)}), gate)

    assert admission == Admission(tail, None, False)
    requeued = list(pending)
    assert [entry.candidate for entry in requeued] == [monster]
    assert requeued[0].refs == _refs(501)  # carried for the next admission
    assert (gate.acquires, gate.releases) == (1, 0)  # failed attempt holds nothing


def test_admit_requeued_monster_is_not_re_probed(tmp_path, monkeypatch):
    monster = _candidate("octo/monster")
    pending = deque([monster, _candidate("octo/tail", repo_id=2)])
    refs = _refs(501)
    probed: list[str] = []

    def probe(full_name: str) -> RemoteRefs:
        probed.append(full_name)
        return refs

    _admit(pending, probe, AdmissionGate(grants=False))

    assert probed == ["octo/monster"]  # the tail is never probed here
    requeued = list(pending)
    assert [entry.candidate for entry in requeued] == [monster]
    assert requeued[0].refs is refs

    # A second admission of the requeued entry must not probe again, and the
    # carried refs must reach the submitted scan.
    seen: list[dict] = []

    def fake_pr(
        repo,
        pack,
        agents,
        *,
        depth,
        attempts,
        retry_delay,
        gate,
        refs,
        gate_reserved,
        session=None,
        pr_limit=None,
        fetch_depth=None,
    ):
        seen.append({"refs": refs, "gate_reserved": gate_reserved})
        return ChannelResult(status="ok")

    monkeypatch.setattr("detect.git_orchestrator.detect_pr_commits_local", fake_pr)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    second_gate = AdmissionGate(grants=False)
    admission = _admit(pending, probe, second_gate, None)
    assert admission is not None and admission.candidate is monster
    assert probed == ["octo/monster"]  # no re-probe of the requeued entry
    _scan_one(
        run_dir,
        GitScanConfig(attempts=1, retry_delay=0.0),
        make_spec(1, frozenset({"pr_metadata"})),
        PACK,
        frozenset({"pr_metadata"}),
        admission.candidate,
        clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        make_repo=lambda dest, full_name: FakeRepo(happy_handler),
        pr_gate=second_gate,
        prefetched=admission.prefetched,
        gate_reserved=admission.gate_reserved,
    )
    assert seen == [{"refs": refs.pr_refs, "gate_reserved": False}]
    assert (second_gate.acquires, second_gate.releases) == (1, 0)  # no permit was taken


def test_admit_falls_back_to_the_sole_monster_when_the_gate_is_busy():
    monster = _candidate("octo/monster")
    pending = deque([monster])
    gate = AdmissionGate(grants=False)
    refs = _refs(501)

    admission = _admit(pending, _probe({"octo/monster": refs}), gate)

    assert admission == Admission(monster, refs, False)  # fetch path blocks on the gate
    assert list(pending) == []
    assert (gate.acquires, gate.releases) == (1, 0)


def test_admit_reserves_a_permit_for_a_monster_when_the_gate_grants():
    monster = _candidate("octo/monster")
    gate = AdmissionGate()

    admission = _admit(deque([monster]), _probe({"octo/monster": _refs(501)}), gate)

    assert admission == Admission(monster, _refs(501), True)
    assert (gate.acquires, gate.held) == (1, 1)


def test_admit_never_touches_the_gate_for_ordinary_repos():
    gate = AdmissionGate(grants=False)
    refs = _refs(500)

    admission = _admit(deque([_candidate("octo/one")]), _probe({"octo/one": refs}), gate)

    assert admission == Admission(_candidate("octo/one"), refs, False)
    assert (gate.acquires, gate.releases) == (0, 0)


def test_admit_drains_an_empty_queue():
    assert _admit(deque(), _probe({}), AdmissionGate()) is None


def test_admit_keeps_scanning_after_a_dead_repo_is_skipped():
    pending = deque([_candidate("octo/gone"), _candidate("octo/one", repo_id=2)])
    probe = _probe(
        {
            "octo/gone": GitError(["ls-refs"], 128, "remote: Repository not found."),
            "octo/one": _refs(3),
        }
    )
    emitted: list = []

    admission = _admit(pending, probe, AdmissionGate(), emitted.append)

    assert [scan.full_name for scan in emitted] == ["octo/gone"]
    assert admission == Admission(_candidate("octo/one", repo_id=2), _refs(3), False)
    assert not pending


def test_scan_one_releases_a_reserved_permit_in_finally(tmp_path, monkeypatch):
    gate = AdmissionGate()
    calls: list[dict] = []

    def fake_pr(
        repo,
        pack,
        agents,
        *,
        depth,
        attempts,
        retry_delay,
        gate,
        refs,
        gate_reserved,
        session=None,
        pr_limit=None,
        fetch_depth=None,
    ):
        calls.append({"refs": refs, "gate_reserved": gate_reserved})
        return ChannelResult(status="ok")

    monkeypatch.setattr("detect.git_orchestrator.detect_pr_commits_local", fake_pr)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    prefetched = _refs(501)
    scan = _scan_one(
        run_dir,
        GitScanConfig(),
        make_spec(1, frozenset({"pr_metadata"})),
        PACK,
        frozenset({"pr_metadata"}),
        _candidate("octo/one"),
        clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        make_repo=lambda dest, full_name: FakeRepo(happy_handler),
        pr_gate=gate,
        prefetched=prefetched,
        gate_reserved=True,
    )

    assert scan.repo_id == 1
    assert calls == [{"refs": prefetched.pr_refs, "gate_reserved": True}]
    assert (gate.acquires, gate.releases, gate.held) == (0, 1, -1)


def test_scan_one_releases_a_reserved_permit_when_the_scan_raises(tmp_path):
    gate = AdmissionGate()
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    def exploding_clone(full_name, dest):
        raise RuntimeError("clone exploded")

    with pytest.raises(RuntimeError, match="clone exploded"):
        _scan_one(
            run_dir,
            GitScanConfig(attempts=1, retry_delay=0.0),
            make_spec(1, frozenset({"file"})),
            PACK,
            frozenset({"file"}),
            _candidate("octo/one"),
            clone_one=exploding_clone,
            make_repo=lambda dest, full_name: FakeRepo(happy_handler),
            pr_gate=gate,
            gate_reserved=True,
        )

    assert (gate.acquires, gate.releases, gate.held) == (0, 1, -1)


def test_scan_one_leaves_the_gate_alone_without_a_reservation(tmp_path):
    gate = AdmissionGate()
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    _scan_one(
        run_dir,
        GitScanConfig(),
        make_spec(1, frozenset({"file"})),
        PACK,
        frozenset({"file"}),
        _candidate("octo/one"),
        clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        make_repo=lambda dest, full_name: FakeRepo(happy_handler),
        pr_gate=gate,
    )

    assert (gate.acquires, gate.releases) == (0, 0)


def _recording_session(monkeypatch):
    opened: list = []
    closed: list = []

    class RecordingSession:
        @classmethod
        def open(cls, repo):
            instance = cls()
            opened.append(instance)
            return instance

        def close(self):
            closed.append(self)

    monkeypatch.setattr(repo_walk, "RepoWalkSession", RecordingSession)
    return opened, closed


def test_scan_one_shares_one_walk_session_across_file_history_and_pr(tmp_path, monkeypatch):
    opened, closed = _recording_session(monkeypatch)
    seen: list[tuple[str, object]] = []

    def fake_files(repo, pack, agents=None, *, session=None):
        seen.append(("file", session))
        return ChannelResult(status="ok")

    def fake_history(repo, pack, agents=None, *, limit=100, session=None):
        seen.append(("history", session))
        return {key: ChannelResult(status="ok") for key in ("author", "commit_trailer", "bot")}

    def fake_pr(
        repo,
        pack,
        agents,
        *,
        depth,
        attempts,
        retry_delay,
        gate,
        refs,
        gate_reserved,
        session=None,
        pr_limit=None,
        fetch_depth=None,
    ):
        seen.append(("pr", session))
        return ChannelResult(status="ok")

    monkeypatch.setattr("detect.git_orchestrator.detect_files_local", fake_files)
    monkeypatch.setattr("detect.git_orchestrator.detect_history_local", fake_history)
    monkeypatch.setattr("detect.git_orchestrator.detect_pr_commits_local", fake_pr)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    active = frozenset({"file", "author", "pr_metadata"})

    scan = _scan_one(
        run_dir,
        GitScanConfig(),
        make_spec(1, active),
        PACK,
        active,
        _candidate("octo/one"),
        clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        make_repo=lambda dest, full_name: FakeRepo(happy_handler),
    )

    assert scan.repo_id == 1
    assert len(opened) == 1
    assert [name for name, _session in seen] == ["file", "history", "pr"]
    assert all(session is opened[0] for _name, session in seen)
    assert closed == opened


def test_scan_one_closes_the_walk_session_when_a_channel_fails(tmp_path, monkeypatch):
    opened, closed = _recording_session(monkeypatch)

    def exploding_files(repo, pack, agents=None, *, session=None):
        raise RuntimeError("file channel exploded")

    monkeypatch.setattr("detect.git_orchestrator.detect_files_local", exploding_files)
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    with pytest.raises(RuntimeError, match="file channel exploded"):
        _scan_one(
            run_dir,
            GitScanConfig(),
            make_spec(1, frozenset({"file"})),
            PACK,
            frozenset({"file"}),
            _candidate("octo/one"),
            clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
            make_repo=lambda dest, full_name: FakeRepo(happy_handler),
        )

    assert len(opened) == 1
    assert closed == opened


def test_scan_one_suppresses_walk_session_close_failures(tmp_path, monkeypatch):
    class ExplodingCloseSession:
        @classmethod
        def open(cls, repo):
            return cls()

        def close(self):
            raise RuntimeError("close exploded")

    monkeypatch.setattr(repo_walk, "RepoWalkSession", ExplodingCloseSession)

    def fake_files(repo, pack, agents=None, *, session=None):
        assert session is not None
        return ChannelResult(status="ok")

    monkeypatch.setattr("detect.git_orchestrator.detect_files_local", fake_files)
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    scan = _scan_one(
        run_dir,
        GitScanConfig(),
        make_spec(1, frozenset({"file"})),
        PACK,
        frozenset({"file"}),
        _candidate("octo/one"),
        clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        make_repo=lambda dest, full_name: FakeRepo(happy_handler),
    )

    assert scan.repo_id == 1


def test_scan_one_degrades_when_the_walk_session_cannot_open(tmp_path, monkeypatch):
    attempts: list[int] = []
    sessions: list[object] = []

    class BrokenSession:
        @classmethod
        def open(cls, repo):
            attempts.append(1)
            raise repo_walk.WalkAnomaly("cat-file failed to start")

    monkeypatch.setattr(repo_walk, "RepoWalkSession", BrokenSession)

    def fake_files(repo, pack, agents=None, *, session=None):
        sessions.append(session)
        return ChannelResult(status="ok")

    def fake_history(repo, pack, agents=None, *, limit=100, session=None):
        sessions.append(session)
        return {key: ChannelResult(status="ok") for key in ("author", "commit_trailer", "bot")}

    monkeypatch.setattr("detect.git_orchestrator.detect_files_local", fake_files)
    monkeypatch.setattr("detect.git_orchestrator.detect_history_local", fake_history)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    active = frozenset({"file", "author"})

    scan = _scan_one(
        run_dir,
        GitScanConfig(),
        make_spec(1, active),
        PACK,
        active,
        _candidate("octo/one"),
        clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        make_repo=lambda dest, full_name: FakeRepo(happy_handler),
    )

    assert scan.repo_id == 1
    assert sessions == [None, None]
    assert attempts == [1]


def test_scan_one_never_opens_a_walk_session_for_branch_only_scans(tmp_path, monkeypatch):
    class ExplodingSession:
        @classmethod
        def open(cls, repo):
            raise AssertionError("branch-only scans must not open a walk session")

    monkeypatch.setattr(repo_walk, "RepoWalkSession", ExplodingSession)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    active = frozenset({"branch"})

    scan = _scan_one(
        run_dir,
        GitScanConfig(),
        make_spec(1, active),
        PACK,
        active,
        _candidate("octo/one"),
        clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        make_repo=lambda dest, full_name: FakeRepo(happy_handler),
    )

    assert scan.repo_id == 1


class FakeOutQueue:
    """in-process stand-in for multiprocessing.Queue."""

    def __init__(self) -> None:
        self.messages: list = []

    def put(self, message) -> None:
        self.messages.append(message)


class FakeCancelEvent:
    def is_set(self) -> bool:
        return False


def _scan_main_isolated(slice_candidates, out_queue, cancel_event, *args):
    """_scan_worker_main binds the cancellation contextvar; never leak it.

    ``out_queue`` occupies positional slot 2 and ``cancel_event`` slot 3; the
    remaining positional args pass through unchanged.
    """
    token = cancellation.bind(cancel_event.is_set)
    try:
        _scan_worker_main(slice_candidates, out_queue, cancel_event, *args)
    finally:
        cancellation.reset(token)


def test_scan_worker_main_emits_a_failed_scan_for_a_dead_repo(tmp_path):
    dead_error = GitError(["ls-refs"], 128, "remote: Repository not found.")

    def probe(full_name: str) -> RemoteRefs:
        raise dead_error

    out_queue = FakeOutQueue()
    _scan_main_isolated(
        [_candidate("octo/gone")],
        out_queue,
        FakeCancelEvent(),
        GitScanConfig(keep=True, scan_root=str(tmp_path)),
        make_spec(1, frozenset({"file"})),
        PACK,
        str(tmp_path),
        1,
        local_values(),
        AdmissionGate(),
        probe,
    )

    assert len(out_queue.messages) == 1
    tag, scan, failure = out_queue.messages[0]
    assert tag == "scan"
    assert scan.full_name == "octo/gone"
    assert scan.document["failure_class"] == "dead"
    assert failure is not None and failure.startswith("octo/gone: GitError:")
    assert not (tmp_path / "octo__gone").exists()


def test_scan_worker_main_submits_with_prefetched_refs_and_reserved_permit(tmp_path, monkeypatch):
    seen: list[dict] = []

    def fake_scan_one(run_dir, cfg, spec, pack, active, candidate, **kwargs):
        seen.append({"candidate": candidate, **kwargs})
        return _failed_scan(candidate, GitError(["git"], 128, "synthetic"), failure_class="fatal")

    monkeypatch.setattr("detect.git_orchestrator._scan_one", fake_scan_one)
    gate = AdmissionGate()
    out_queue = FakeOutQueue()
    _scan_main_isolated(
        [_candidate("octo/monster")],
        out_queue,
        FakeCancelEvent(),
        GitScanConfig(keep=True, scan_root=str(tmp_path)),
        make_spec(1, frozenset({"pr_metadata"}), windows={"prs": 1000}),
        PACK,
        str(tmp_path),
        1,
        local_values(),
        gate,
        lambda full_name: _refs(501),
    )

    assert len(seen) == 1
    assert seen[0]["candidate"]["full_name"] == "octo/monster"
    assert seen[0]["prefetched"] == _refs(501)
    assert seen[0]["gate_reserved"] is True
    # The fake _scan_one never releases; the real release path is covered by
    # test_scan_one_releases_a_reserved_permit_in_finally.
    assert gate.acquires == 1 and gate.held == 1
    assert out_queue.messages and out_queue.messages[0][0] == "scan"


def test_scan_worker_main_caps_probed_refs_to_the_pr_window(tmp_path, monkeypatch):
    seen: list[dict] = []

    def fake_scan_one(run_dir, cfg, spec, pack, active, candidate, **kwargs):
        seen.append(kwargs)
        return _failed_scan(candidate, GitError(["git"], 128, "synthetic"), failure_class="fatal")

    monkeypatch.setattr("detect.git_orchestrator._scan_one", fake_scan_one)
    gate = AdmissionGate()
    _scan_main_isolated(
        [_candidate("octo/monster")],
        FakeOutQueue(),
        FakeCancelEvent(),
        GitScanConfig(keep=True, scan_root=str(tmp_path)),
        make_spec(1, frozenset({"pr_metadata"})),
        PACK,
        str(tmp_path),
        1,
        local_values(),
        gate,
        lambda full_name: _refs(501),
    )

    # The default 100-PR window keeps only the newest refs, so the repo is no
    # longer a monster and never takes a fleet permit.
    assert sorted(seen[0]["prefetched"].pr_refs) == list(range(401, 501))
    assert seen[0]["gate_reserved"] is False
    assert gate.acquires == 0


def test_git_scan_config_defaults_pr_gate_permits_to_32():
    assert GitScanConfig().pr_gate_permits == 32


def test_pr_gate_permits_from_env_reads_a_positive_override(monkeypatch):
    monkeypatch.setenv("GITCORPUS_PR_GATE", "64")
    assert pr_gate_permits_from_env() == 64


@pytest.mark.parametrize("raw", ["", " ", "abc", "0", "-5", "3.5"])
def test_pr_gate_permits_from_env_falls_back_to_32(monkeypatch, raw):
    monkeypatch.setenv("GITCORPUS_PR_GATE", raw)
    assert pr_gate_permits_from_env() == 32


def test_pr_gate_permits_from_env_defaults_to_32_when_unset(monkeypatch):
    monkeypatch.delenv("GITCORPUS_PR_GATE", raising=False)
    assert pr_gate_permits_from_env() == 32


class _GateRecorded(RuntimeError):
    """Stops the spawn path the moment the fleet gate is built."""


class _RecordingGateContext:
    def __init__(self) -> None:
        self.permits: list[int] = []

    def Queue(self):
        return object()

    def Event(self):
        return object()

    def Value(self, *_args):
        return object()

    def BoundedSemaphore(self, value):
        self.permits.append(value)
        raise _GateRecorded()


@pytest.mark.parametrize(("configured", "expected"), [(128, 128), (0, 1), (-4, 1)])
def test_run_git_detection_processes_builds_the_gate_with_the_configured_permits(
    tmp_path, monkeypatch, configured, expected
):
    context = _RecordingGateContext()
    monkeypatch.setattr(multiprocessing, "get_context", lambda name: context)
    with pytest.raises(_GateRecorded):
        _run_git_detection_processes(
            None,
            1,
            make_spec(1, frozenset()),
            PACK,
            GitScanConfig(pr_gate_permits=configured),
            tmp_path,
            tmp_path,
            [],
            0,
            [],
            _offline_refs,
        )
    assert context.permits == [expected]


class _ScriptedQueue:
    """multiprocessing.Queue stand-in: `live` messages arrive while the parent
    polls (a scripted None is one poll that times out empty); `late` ones only
    surface in the drain after every worker exited."""

    def __init__(self) -> None:
        self.live: deque = deque()
        self.late: deque = deque()
        self.closed = False

    def get(self, timeout=None):
        if self.live:
            message = self.live.popleft()
            if message is not None:
                return message
        raise queue.Empty

    def get_nowait(self):
        for pending in (self.live, self.late):
            if pending:
                return pending.popleft()
        raise queue.Empty

    def close(self) -> None:
        self.closed = True


class _ScriptedProcess:
    def __init__(self, context: _ScriptedContext, args: tuple) -> None:
        self._context = context
        self.args = args
        self.exitcode: int | None = None
        self.pid = 0
        self.joins = 0

    def start(self) -> None:
        index = len(self._context.started)
        if index == self._context.fail_start_at:
            raise OSError("spawn refused")
        self._context.started.append(self)
        script = self._context.scripts[index] if index < len(self._context.scripts) else []
        self._context.queue.live.extend(script)
        self.exitcode = None if self._context.stay_alive else 0

    def is_alive(self) -> bool:
        return self.exitcode is None

    def join(self, timeout=None) -> None:
        self.joins += 1


class _ScriptedContext:
    """A spawn context whose workers replay canned messages instead of scanning,
    so the parent's message loop is exercised on every platform."""

    def __init__(self, scripts=(), *, late=(), stay_alive=False, fail_start_at=None) -> None:
        self.scripts = [list(script) for script in scripts]
        self.stay_alive = stay_alive
        self.fail_start_at = fail_start_at
        self.queue = _ScriptedQueue()
        self.queue.late.extend(late)
        self.cancel_event = threading.Event()
        self.started: list[_ScriptedProcess] = []

    def Queue(self):
        return self.queue

    def Event(self):
        return self.cancel_event

    def Value(self, *_args):
        return object()

    def BoundedSemaphore(self, value):
        return threading.BoundedSemaphore(value)

    def Process(self, *, target, args, daemon):
        assert target is _scan_worker_main
        assert daemon is True
        return _ScriptedProcess(self, args)


_POOL_CANDIDATES = [
    {"repo_id": 1, "full_name": "octo/one", "stargazers": 10},
    {"repo_id": 2, "full_name": "octo/two", "stargazers": 5},
]


def _pool_scan(index: int, failure_class: str | None = None):
    return _failed_scan(
        _POOL_CANDIDATES[index], RuntimeError("scripted"), failure_class=failure_class
    )


@pytest.fixture()
def scripted_pool(clean_db, tmp_path, monkeypatch):
    """Drive _run_git_detection_processes against a _ScriptedContext."""
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine, {"kind": "detect"}, api_version="2022-11-28", kind="detect", source_run_id=source_id
    )
    run_dir = tmp_path / "clones" / f"detect-{detect_run}"
    killed: list[_ScriptedProcess] = []
    removed: list[Path] = []
    monkeypatch.setattr("detect.git_orchestrator.contain_process_tree", lambda: False)
    monkeypatch.setattr("detect.git_orchestrator._kill_tree", killed.append)
    monkeypatch.setattr("detect.git_orchestrator._remove_tree", removed.append)

    def run(context: _ScriptedContext, *, keep: bool = False, warnings: list[str] | None = None):
        monkeypatch.setattr(multiprocessing, "get_context", lambda name: context)
        return _run_git_detection_processes(
            engine,
            detect_run,
            make_spec(source_id, frozenset({"file"})),
            PACK,
            GitScanConfig(scan_root=str(tmp_path / "clones"), keep=keep, processes=2),
            tmp_path / "clones",
            run_dir,
            list(_POOL_CANDIDATES),
            len(_POOL_CANDIDATES),
            [] if warnings is None else warnings,
            _offline_refs,
        )

    def persisted() -> list[int]:
        with engine.connect() as connection:
            return list(
                connection.execute(
                    text("SELECT repo_id FROM run_items WHERE run_id = :run ORDER BY repo_id"),
                    {"run": detect_run},
                ).scalars()
            )

    return SimpleNamespace(
        run=run, persisted=persisted, run_dir=run_dir, killed=killed, removed=removed
    )


def test_process_pool_settles_every_scan_and_defers_transient_clones(scripted_pool):
    context = _ScriptedContext(
        [
            [("scan", _pool_scan(0, failure_class="transient"), None)],
            [("scan", _pool_scan(1), "octo/two: boom")],
        ]
    )
    warnings: list[str] = []
    records, failures, stopped_for_disk, lost = scripted_pool.run(context, warnings=warnings)
    assert [record.repo_id for record in records] == [1, 2]
    assert failures == ["octo/two: boom"]
    assert (stopped_for_disk, lost) == (False, False)
    assert warnings == []
    assert scripted_pool.persisted() == [1, 2]
    # Candidates are dealt round-robin, one slice per worker.
    assert [process.args[0] for process in context.started] == [
        [_POOL_CANDIDATES[0]],
        [_POOL_CANDIDATES[1]],
    ]
    # The deferred transient clone is kept for its retry wave; the settled one
    # is swept, then the run directory itself.
    run_dir = scripted_pool.run_dir
    assert scripted_pool.removed == [run_dir / "octo__two", run_dir]
    assert all(process.joins == 1 for process in context.started)
    assert scripted_pool.killed == []
    assert context.queue.closed


def test_process_pool_keep_leaves_every_clone_on_disk(scripted_pool):
    context = _ScriptedContext([[("scan", _pool_scan(0), None)], [("scan", _pool_scan(1), None)]])
    records, failures, _stopped, _lost = scripted_pool.run(context, keep=True)
    assert [record.repo_id for record in records] == [1, 2]
    assert failures == []
    assert scripted_pool.removed == []


def test_process_pool_low_disk_stop_is_not_reported_as_lost_workers(scripted_pool):
    context = _ScriptedContext([[(_LOW_DISK_MARKER, 512.0)], [("scan", _pool_scan(1), None)]])
    warnings: list[str] = []
    records, failures, stopped_for_disk, lost = scripted_pool.run(context, warnings=warnings)
    assert [record.repo_id for record in records] == [2]
    assert failures == []
    assert (stopped_for_disk, lost) == (True, False)
    assert len(warnings) == 1
    assert warnings[0].startswith("low disk: only 512 MB free")
    assert "stopped scheduling after 0 of 2 repos" in warnings[0]


def test_process_pool_flags_workers_that_exit_before_delivering(scripted_pool):
    context = _ScriptedContext([[("scan", _pool_scan(0), None)], []])
    warnings: list[str] = []
    records, failures, stopped_for_disk, lost = scripted_pool.run(context, warnings=warnings)
    assert [record.repo_id for record in records] == [1]
    assert (stopped_for_disk, lost) == (False, True)
    assert warnings == ["scan workers stopped early: 1 of 2 repos scanned"]
    assert scripted_pool.persisted() == [1]


def test_process_pool_drains_messages_that_land_after_the_workers_exit(scripted_pool):
    context = _ScriptedContext(
        [[], []],
        late=[
            (_LOW_DISK_MARKER, 100.0),
            ("scan", _pool_scan(0), None),
            ("scan", _pool_scan(1), "octo/two: late failure"),
        ],
    )
    warnings: list[str] = []
    records, failures, stopped_for_disk, lost = scripted_pool.run(context, warnings=warnings)
    assert [record.repo_id for record in records] == [1, 2]
    assert failures == ["octo/two: late failure"]
    assert (stopped_for_disk, lost) == (True, False)
    assert len(warnings) == 1 and warnings[0].startswith("low disk: only 100 MB free")
    assert scripted_pool.persisted() == [1, 2]


def test_process_pool_cancellation_stops_and_kills_live_workers(scripted_pool):
    context = _ScriptedContext([[], []], stay_alive=True)
    token = cancellation.bind(lambda: True)
    try:
        with pytest.raises(RunCancelled):
            scripted_pool.run(context)
    finally:
        cancellation.reset(token)
    assert context.cancel_event.is_set()
    assert scripted_pool.killed == context.started
    assert all(process.joins == 1 for process in context.started)
    # A cancelled run keeps its clones for the resume.
    assert scripted_pool.removed == []
    assert context.queue.closed
    assert scripted_pool.persisted() == []


def test_process_pool_waits_out_slow_workers_and_reaps_hung_ones(scripted_pool):
    # Worker 0 is quiet for one poll before delivering; both then hang instead
    # of exiting, so the parent stops on its delivered count and reaps them.
    context = _ScriptedContext(
        [[None, ("scan", _pool_scan(0), None)], [("scan", _pool_scan(1), None)]],
        stay_alive=True,
    )
    warnings: list[str] = []
    records, failures, stopped_for_disk, lost = scripted_pool.run(
        context, keep=True, warnings=warnings
    )
    assert [record.repo_id for record in records] == [1, 2]
    assert (failures, stopped_for_disk, lost, warnings) == ([], False, False, [])
    assert scripted_pool.killed == context.started
    assert all(process.joins == 1 for process in context.started)


def test_process_pool_kills_started_workers_when_a_spawn_fails(scripted_pool):
    context = _ScriptedContext([[], []], stay_alive=True, fail_start_at=1)
    with pytest.raises(OSError, match="spawn refused"):
        scripted_pool.run(context)
    assert len(context.started) == 1
    assert scripted_pool.killed == context.started
    assert context.queue.closed


def _phase_metrics_lines(directory: Path) -> list[dict]:
    rows: list[dict] = []
    for path in sorted(directory.glob("phase-metrics-*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            rows.append(json.loads(line))
    return rows


def test_phase_metrics_writer_appends_json_lines(monkeypatch, tmp_path):
    monkeypatch.setenv(phase_metrics.PHASE_METRICS_ENV, str(tmp_path / "metrics"))
    phase_metrics.write_phase_metrics(
        phase_metrics.RepoPhaseMetrics(full_name="octo/one", probe_ms=1.5)
    )
    phase_metrics.write_phase_metrics(phase_metrics.RepoPhaseMetrics(full_name="octo/two"))

    rows = _phase_metrics_lines(tmp_path / "metrics")
    assert [row["full_name"] for row in rows] == ["octo/one", "octo/two"]
    assert set(rows[0]) == {
        "full_name",
        "probe_ms",
        "clone_ms",
        "files_ms",
        "history_ms",
        "pr_listing_ms",
        "pr_fetch_ms",
        "walk_ms",
        "total_ms",
        "refs_count",
        "gated",
        "gate_wait_ms",
        "cat_file_spawns",
    }
    assert rows[0]["probe_ms"] == 1.5
    assert rows[0]["clone_ms"] is None


def test_phase_metrics_writer_is_silent_when_unset(monkeypatch, tmp_path):
    monkeypatch.delenv(phase_metrics.PHASE_METRICS_ENV, raising=False)
    phase_metrics.write_phase_metrics(phase_metrics.RepoPhaseMetrics(full_name="octo/one"))
    assert list(tmp_path.iterdir()) == []


def test_phase_metrics_writer_survives_a_write_failure(monkeypatch, tmp_path):
    target = tmp_path / "not-a-directory"
    target.write_text("filed", encoding="utf-8")
    monkeypatch.setenv(phase_metrics.PHASE_METRICS_ENV, str(target))
    phase_metrics.write_phase_metrics(phase_metrics.RepoPhaseMetrics(full_name="octo/one"))


def test_scan_one_appends_a_phase_metrics_line_when_enabled(tmp_path, monkeypatch):
    metrics_dir = tmp_path / "metrics"
    monkeypatch.setenv(phase_metrics.PHASE_METRICS_ENV, str(metrics_dir))
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    scan = _scan_one(
        run_dir,
        GitScanConfig(),
        make_spec(1, frozenset({"file"})),
        PACK,
        frozenset({"file"}),
        _candidate("octo/one"),
        clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        make_repo=lambda dest, full_name: FakeRepo(happy_handler),
        probe_ms=12.5,
    )

    assert scan.repo_id == 1
    rows = _phase_metrics_lines(metrics_dir)
    assert len(rows) == 1
    row = rows[0]
    assert row["full_name"] == "octo/one"
    assert row["probe_ms"] == 12.5
    assert isinstance(row["clone_ms"], float)
    assert isinstance(row["files_ms"], float)
    assert isinstance(row["total_ms"], float)
    assert isinstance(row["cat_file_spawns"], int)
    assert row["history_ms"] is None
    assert row["pr_listing_ms"] is None
    assert row["pr_fetch_ms"] is None
    assert row["walk_ms"] is None
    assert row["refs_count"] is None
    assert row["gated"] is None
    assert row["gate_wait_ms"] is None


def test_scan_one_writes_no_metrics_when_the_env_is_unset(tmp_path, monkeypatch):
    monkeypatch.delenv(phase_metrics.PHASE_METRICS_ENV, raising=False)
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    _scan_one(
        run_dir,
        GitScanConfig(),
        make_spec(1, frozenset({"file"})),
        PACK,
        frozenset({"file"}),
        _candidate("octo/one"),
        clone_one=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        make_repo=lambda dest, full_name: FakeRepo(happy_handler),
    )

    assert not [path for path in tmp_path.rglob("phase-metrics-*.jsonl")]


def test_scan_worker_main_measures_and_forwards_probe_ms(tmp_path, monkeypatch):
    seen: list[dict] = []

    def fake_scan_one(run_dir, cfg, spec, pack, active, candidate, **kwargs):
        seen.append(kwargs)
        return _failed_scan(candidate, GitError(["git"], 128, "synthetic"), failure_class="fatal")

    def slow_probe(full_name: str) -> RemoteRefs:
        # 60ms clears Windows' 15.6ms monotonic tick so the elapsed reading
        # can never round to zero.
        time.sleep(0.06)
        return _offline_refs(full_name)

    monkeypatch.setattr("detect.git_orchestrator._scan_one", fake_scan_one)
    out_queue = FakeOutQueue()
    _scan_main_isolated(
        [_candidate("octo/one")],
        out_queue,
        FakeCancelEvent(),
        GitScanConfig(keep=True, scan_root=str(tmp_path)),
        make_spec(1, frozenset({"file"})),
        PACK,
        str(tmp_path),
        1,
        local_values(),
        AdmissionGate(),
        slow_probe,
    )

    assert len(seen) == 1
    assert seen[0]["probe_ms"] >= 20.0


def test_scan_worker_main_records_probe_metrics_for_dead_repos(tmp_path, monkeypatch):
    metrics_dir = tmp_path / "metrics"
    monkeypatch.setenv(phase_metrics.PHASE_METRICS_ENV, str(metrics_dir))
    dead_error = GitError(["ls-refs"], 128, "remote: Repository not found.")

    def probe(full_name: str) -> RemoteRefs:
        raise dead_error

    out_queue = FakeOutQueue()
    _scan_main_isolated(
        [_candidate("octo/gone")],
        out_queue,
        FakeCancelEvent(),
        GitScanConfig(keep=True, scan_root=str(tmp_path)),
        make_spec(1, frozenset({"file"})),
        PACK,
        str(tmp_path),
        1,
        local_values(),
        AdmissionGate(),
        probe,
    )

    rows = _phase_metrics_lines(metrics_dir)
    assert len(rows) == 1
    assert rows[0]["full_name"] == "octo/gone"
    assert rows[0]["probe_ms"] is not None
    assert rows[0]["clone_ms"] is None


HYBRID_PACK = Pack(
    version="hybrid-v1",
    agents={"Claude Code": "https://claude.com", "Codex": "https://openai.com"},
    authors=(Pattern(r"noreply@anthropic\.com", "Claude Code"),),
    files=(Pattern(r"CLAUDE\.md", "Claude Code"),),
    branches=(Pattern("claude/", "Claude Code"),),
    labels=(Pattern("^codex$", "Codex"),),
    bots=(),
    generic_weights={},
    exclusions=frozenset(),
)


def test_hybrid_detection_merges_pr_metadata_into_git_scans(clean_db, tmp_path, monkeypatch):
    from detect.attribution import Hit

    engine = clean_db()
    source_id = seed_source(engine)
    freeze_pack(engine, HYBRID_PACK)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    fetched: list[str] = []

    def pr_fetch(full_name: str) -> ChannelResult:
        fetched.append(full_name)
        if full_name == "octo/two":
            return ChannelResult(status="partial", note="HTTP 502")
        return ChannelResult(
            hits=(Hit("Codex", "label", {"pr": 3, "label": "codex", "match": "codex"}),),
            stats={"created_at": {3: "2026-01-01T00:00:00Z"}},
        )

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    config = GitScanConfig(depth=100, keep=False, scan_root=str(tmp_path / "clones"), workers=2)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(
            source_id,
            frozenset({"file", "label", "issue"}),
            source="hybrid",
            pack_version=HYBRID_PACK.version,
        ),
        HYBRID_PACK,
        config=config,
        clone_fn=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
        pr_fetch=pr_fetch,
    )

    assert sorted(fetched) == ["octo/one", "octo/two"]
    summary = payload.result_summary
    assert summary["source"] == "hybrid"
    assert summary["skipped_channels"] == ["issue"]
    assert summary["pr_api"]["statuses"] == {"ok": 1, "partial": 1}
    by_name = {item.full_name: item.detection for item in payload.items}
    assert by_name["octo/one"]["channels"]["label"] == "ok"
    assert by_name["octo/one"]["agents"] == ["Claude Code", "Codex"]
    assert by_name["octo/one"]["first_signal_at"] == "2026-01-01T00:00:00Z"
    assert by_name["octo/two"]["channels"]["file"] == "ok"
    assert by_name["octo/two"]["pr_api"] == "partial"
    assert by_name["octo/two"]["unavailable"] is False
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT r.full_name, d.channel, d.agent FROM detection_evidence d"
                " JOIN repos r ON r.id = d.repo_id WHERE d.run_id = :run"
            ),
            {"run": detect_run},
        ).all()
        stored = (
            connection.execute(
                text(
                    "SELECT detection->>'pr_api' FROM run_items WHERE run_id = :run"
                    " ORDER BY repo_id"
                ),
                {"run": detect_run},
            )
            .scalars()
            .all()
        )
    assert ("octo/one", "label", "Codex") in rows
    assert stored == ["ok", "partial"]


def test_hybrid_detection_requires_api_credentials(clean_db, tmp_path):
    engine = clean_db()
    source_id = seed_source(engine)
    with pytest.raises(ValueError, match="hybrid detection needs API credentials"):
        run_git_detection(
            engine,
            1,
            make_spec(source_id, frozenset({"file"}), source="hybrid"),
            PACK,
            config=GitScanConfig(scan_root=str(tmp_path / "clones")),
        )


def test_plain_git_detection_never_calls_the_pr_api(clean_db, tmp_path, monkeypatch):
    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )

    def pr_fetch(full_name: str) -> ChannelResult:
        raise AssertionError("git mode must not fetch PR metadata")

    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file", "label"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
        pr_fetch=pr_fetch,
    )
    assert payload.result_summary["skipped_channels"] == ["label"]
    assert "pr_api" not in payload.result_summary


def test_run_git_detection_survives_a_repo_whose_enrichment_and_persist_fail(
    clean_db, tmp_path, monkeypatch
):
    """One repository's post-scan crash is a warning, never a failed run."""
    import detect.git_orchestrator as git_orchestrator

    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )
    real_persist = git_orchestrator._persist_scan

    def flaky_persist(engine_, run_id, scan, pack, checkpoint=None):
        if scan.full_name == "octo/one":
            raise RuntimeError("db hiccup")
        return real_persist(engine_, run_id, scan, pack, checkpoint)

    def pr_fetch(full_name):
        if full_name == "octo/one":
            # PrSidecar swallows fetch errors itself, so break the merge instead.
            return object()
        return ChannelResult(status="ok")

    monkeypatch.setattr(git_orchestrator, "_persist_scan", flaky_persist)
    monkeypatch.setattr(git_orchestrator.time, "sleep", lambda seconds: None)
    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    payload = run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"}), source="hybrid"),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
        pr_fetch=pr_fetch,
    )
    assert sorted(item.full_name for item in payload.items) == ["octo/one", "octo/two"]
    assert payload.incomplete
    assert any("octo/one: enrichment skipped" in warning for warning in payload.warnings)
    assert any("octo/one: evidence not saved" in warning for warning in payload.warnings)
    with engine.connect() as connection:
        saved = connection.scalars(
            text("SELECT full_name FROM run_items WHERE run_id = :run"), {"run": detect_run}
        ).all()
    assert saved == ["octo/two"]


def test_admit_submits_unprobed_when_the_probe_raises_unexpectedly():
    def probe(full_name):
        raise subprocess.TimeoutExpired(["git"], 30)

    pending = deque([{"full_name": "octo/one", "repo_id": 1}])
    admission = _admit(pending, probe, None)
    assert admission is not None
    assert admission.prefetched is None


def _detect_run(engine, source_id: int) -> int:
    return create_run(
        engine,
        {"kind": "detect"},
        api_version="2022-11-28",
        kind="detect",
        source_run_id=source_id,
    )


def _checkpoints(engine, run_id: int) -> dict[int, bool]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT repo_id, clean FROM detection_checkpoints WHERE run_id = :run"),
            {"run": run_id},
        ).all()
    return {repo_id: clean for repo_id, clean in rows}


def test_resume_keeps_cleanly_finished_repos_and_rescans_only_the_rest(
    clean_db, tmp_path, monkeypatch
):
    from serve.executor import reset_run_artifacts

    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = _detect_run(engine, source_id)
    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    spec = make_spec(source_id, frozenset({"file", "commit_trailer", "pr_metadata"}))
    config = GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1, attempts=1)
    clone = lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True)  # noqa: E731

    broken: set[str] = {"octo/two"}

    def fake_pr(repo, pack, agents, **kwargs):
        if repo.full_name in broken:
            return ChannelResult(
                status="partial", note="pull refs fetch failed: fatal: expected 'acknowledgments'"
            )
        return ChannelResult(status="ok", note="no pull requests found")

    class NamedRepo(FakeRepo):
        def __init__(self, full_name):
            super().__init__(happy_handler)
            self.full_name = full_name

    monkeypatch.setattr("detect.git_orchestrator.detect_pr_commits_local", fake_pr)
    first = run_git_detection(
        engine,
        detect_run,
        spec,
        PACK,
        config=config,
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: NamedRepo(full_name),
    )
    assert first.incomplete
    assert _checkpoints(engine, detect_run) == {1: True, 2: False}
    first_one = next(item.detection for item in first.items if item.full_name == "octo/one")

    reset_run_artifacts(engine, detect_run, keep_finished=True)
    with engine.connect() as connection:
        kept = connection.scalars(
            text("SELECT full_name FROM run_items WHERE run_id = :run"), {"run": detect_run}
        ).all()
        kept_evidence = connection.scalar(
            text("SELECT count(*) FROM detection_evidence WHERE run_id = :run AND repo_id = 2"),
            {"run": detect_run},
        )
    assert kept == ["octo/one"]
    assert kept_evidence == 0

    scanned: list[str] = []
    broken.clear()

    def factory(dest, full_name=None):
        scanned.append(full_name)
        return NamedRepo(full_name)

    second = run_git_detection(
        engine, detect_run, spec, PACK, config=config, clone_fn=clone, repo_factory=factory
    )
    assert scanned == ["octo/two"]
    assert not second.incomplete
    assert second.total_count == 2
    assert [item.full_name for item in second.items] == ["octo/one", "octo/two"]
    assert second.items[0].detection == first_one
    assert second.field_stats["clone"]["resumed"] == 1
    # The kept repo's checkpointed contribution folds in exactly as a rescan would.
    fresh = run_git_detection(
        engine,
        _detect_run(engine, source_id),
        spec,
        PACK,
        config=config,
        clone_fn=clone,
        repo_factory=lambda dest, full_name=None: NamedRepo(full_name),
    )
    assert second.result_summary == fresh.result_summary
    assert second.result_summary["repos_scanned"] == 2
    assert _checkpoints(engine, detect_run) == {1: True, 2: True}
    with engine.connect() as connection:
        evidence_one = connection.scalar(
            text("SELECT count(*) FROM detection_evidence WHERE run_id = :run AND repo_id = 1"),
            {"run": detect_run},
        )
    assert evidence_one > 0  # the kept repo's evidence survived the resume
    with engine.connect() as connection:
        dupes = connection.scalar(
            text(
                "SELECT count(*) FROM (SELECT repo_id, channel, evidence::text"
                " FROM detection_evidence WHERE run_id = :run"
                " GROUP BY 1, 2, 3 HAVING count(*) > 1) d"
            ),
            {"run": detect_run},
        )
    assert dupes == 0


def test_full_reset_still_clears_checkpoints(clean_db, tmp_path, monkeypatch):
    from serve.executor import reset_run_artifacts

    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = _detect_run(engine, source_id)
    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    assert _checkpoints(engine, detect_run) == {1: True, 2: True}
    reset_run_artifacts(engine, detect_run)
    assert _checkpoints(engine, detect_run) == {}


def test_load_finished_drops_unreadable_checkpoints_for_a_clean_rescan(
    clean_db, tmp_path, monkeypatch
):
    from detect.git_orchestrator import _load_finished

    engine = clean_db()
    source_id = seed_source(engine)
    detect_run = _detect_run(engine, source_id)
    monkeypatch.setattr("detect.git_orchestrator.free_disk_mb", lambda path: 10_000.0)
    run_git_detection(
        engine,
        detect_run,
        make_spec(source_id, frozenset({"file"})),
        PACK,
        config=GitScanConfig(scan_root=str(tmp_path / "clones"), workers=1),
        clone_fn=lambda full_name, dest: dest.mkdir(parents=True, exist_ok=True),
        repo_factory=lambda dest, full_name=None: FakeRepo(happy_handler),
    )
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE detection_checkpoints SET contribution = '{\"old_field\": 1}'"
                " WHERE run_id = :run AND repo_id = 2"
            ),
            {"run": detect_run},
        )
    finished = _load_finished(engine, detect_run, {1, 2})
    assert sorted(finished) == [1]
    with engine.connect() as connection:
        left = connection.scalar(
            text("SELECT count(*) FROM detection_evidence WHERE run_id = :run AND repo_id = 2"),
            {"run": detect_run},
        )
    assert left == 0
    assert _checkpoints(engine, detect_run) == {1: True}
