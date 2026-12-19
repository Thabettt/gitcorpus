from __future__ import annotations

import json

import httpx

from detect import gitio
from detect.channels import detect_history, detect_pr_metadata, detect_prs
from detect.estimate import estimate
from detect.git_orchestrator import GitScanConfig
from detect.windows import (
    GIT_INFINITE_DEPTH,
    first_page_size,
    git_depth,
    is_unbounded,
    parse_window_text,
    window_label,
)
from serve.detect import depth_inputs
from tests.unit.test_detect_channels import PACK, make_deps


def test_window_helpers_treat_none_as_max():
    assert git_depth(None) == GIT_INFINITE_DEPTH
    assert git_depth(250) == 250
    assert is_unbounded(None) and is_unbounded(GIT_INFINITE_DEPTH)
    assert not is_unbounded(100)
    assert window_label(None) == "all"
    assert window_label(GIT_INFINITE_DEPTH) == "all"
    assert window_label(40) == "40"
    assert first_page_size(None) == 100
    assert first_page_size(40) == 40
    assert first_page_size(1000) == 100


def test_parse_window_text_reads_numbers_max_and_blank():
    assert parse_window_text("") == 100
    assert parse_window_text("  250 ") == 250
    assert parse_window_text("MAX") is None
    assert parse_window_text("all") is None
    assert parse_window_text("lots") == "lots"


def test_depth_inputs_reports_bad_values_and_keeps_legacy_clone_depth():
    values, raw, errors = depth_inputs(
        {"commit_depth": "", "clone_depth": "300", "pr_depth": "max", "pr_commit_depth": "0"}
    )
    assert values == {"commit_depth": 300, "pr_depth": None, "pr_commit_depth": 100}
    assert raw == {"commit_depth": "300", "pr_depth": "max", "pr_commit_depth": "0"}
    assert errors == ["Commits per PR must be a whole number from 1 to 100,000 or max."]


def _history_node(oid: str) -> dict:
    return {
        "oid": oid,
        "committedDate": "2026-01-01T00:00:00Z",
        "message": "work",
        "author": {"name": "h", "email": "h@example.com", "user": {"login": "h"}},
        "committer": {"name": "h", "email": "h@example.com", "user": {"login": "h"}},
    }


def _history_handler(total: int, seen: list[dict], *, fail_after: int | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        variables = json.loads(request.content)["variables"]
        seen.append(variables)
        start = int(variables.get("after") or 0)
        if fail_after is not None and start >= fail_after:
            return httpx.Response(502)
        stop = min(total, start + variables["limit"])
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "defaultBranchRef": {"name": "main"},
                        "object": {
                            "history": {
                                "totalCount": total,
                                "pageInfo": {"hasNextPage": stop < total, "endCursor": str(stop)},
                                "nodes": [_history_node(f"c{i}") for i in range(start, stop)],
                            }
                        },
                    }
                }
            },
        )

    return handler


def test_detect_history_pages_past_100_commits_and_stops_at_the_window():
    seen: list[dict] = []
    result = detect_history(make_deps(_history_handler(450, seen)), "octo/repo", PACK, limit=250)
    assert result["author"].status == "ok"
    assert result["author"].stats["window_commits"] == 250
    assert [call["limit"] for call in seen] == [100, 100, 50]
    assert result["bot"].note.startswith("window: last 250 commits")


def test_detect_history_max_reads_the_whole_history():
    seen: list[dict] = []
    result = detect_history(make_deps(_history_handler(230, seen)), "octo/repo", PACK, limit=None)
    assert result["author"].stats["window_commits"] == 230
    assert result["author"].stats["total_commits"] == 230
    assert len(seen) == 3
    assert result["bot"].note.startswith("window: all commits")


def test_detect_history_keeps_read_pages_when_a_later_page_fails(monkeypatch):
    monkeypatch.setattr("detect.channels.time.sleep", lambda seconds: None)
    seen: list[dict] = []
    handler = _history_handler(450, seen, fail_after=200)
    result = detect_history(make_deps(handler), "octo/repo", PACK, limit=None)
    assert result["author"].status == "partial"
    assert result["author"].stats["window_commits"] == 200
    assert "history stopped after 200 commits" in result["author"].note


def test_detect_history_default_window_keeps_the_single_unpaged_query():
    seen: list[dict] = []
    detect_history(make_deps(_history_handler(450, seen)), "octo/repo", PACK)
    assert seen == [{"owner": "octo", "name": "repo", "limit": 100}]


def _pr_node(number: int, commits: int, page: int) -> dict:
    shown = min(commits, page)
    return {
        "number": number,
        "createdAt": "2026-01-01T00:00:00Z",
        "headRefName": f"feature-{number}",
        "bodyText": "",
        "author": {"login": "human"},
        "labels": {"nodes": []},
        "comments": {"nodes": []},
        "commits": {
            "pageInfo": {"hasNextPage": commits > shown, "endCursor": str(shown)},
            "nodes": [
                {"commit": {"oid": f"p{number}-{i}", "author": {"user": {"login": "h"}}}}
                for i in range(shown)
            ],
        },
    }


def _pr_handler(prs: int, commits_per_pr: int, seen: list[tuple[str, dict]]):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        variables = body["variables"]
        if "pullRequest(number:" in body["query"]:
            seen.append(("commits", variables))
            start = int(variables["after"])
            stop = min(commits_per_pr, start + variables["limit"])
            number = variables["number"]
            return httpx.Response(
                200,
                json={
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "commits": {
                                    "pageInfo": {
                                        "hasNextPage": stop < commits_per_pr,
                                        "endCursor": str(stop),
                                    },
                                    "nodes": [
                                        {"commit": {"oid": f"p{number}-{i}", "author": None}}
                                        for i in range(start, stop)
                                    ],
                                }
                            }
                        }
                    }
                },
            )
        seen.append(("prs", variables))
        start = int(variables.get("after") or 0)
        stop = min(prs, start + variables["limit"])
        page = int(body["query"].split("commits(first: ")[1].split(")")[0])
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "pullRequests": {
                            "pageInfo": {"hasNextPage": stop < prs, "endCursor": str(stop)},
                            "nodes": [
                                _pr_node(prs - i, commits_per_pr, page) for i in range(start, stop)
                            ],
                        }
                    }
                }
            },
        )

    return handler


def test_detect_prs_pages_prs_and_reads_every_commit_with_max():
    seen: list[tuple[str, dict]] = []
    result = detect_prs(
        make_deps(_pr_handler(150, 230, seen)),
        "octo/repo",
        PACK,
        limit=150,
        commit_limit=None,
    )
    assert result.status == "ok"
    pr_calls = [variables for kind, variables in seen if kind == "prs"]
    assert [call["limit"] for call in pr_calls] == [100, 50]
    commit_calls = [variables for kind, variables in seen if kind == "commits"]
    # 150 PRs x two follow-up pages (100 + 30) past the first 100 commits.
    assert len(commit_calls) == 300
    assert result.note == "window: most recent 150 PRs; all commits per PR"


def test_detect_prs_caps_commits_per_pr_below_one_page():
    seen: list[tuple[str, dict]] = []
    result = detect_prs(
        make_deps(_pr_handler(3, 80, seen)), "octo/repo", PACK, limit=100, commit_limit=40
    )
    assert result.status == "ok"
    assert [kind for kind, _ in seen] == ["prs"]
    assert result.note == "window: most recent 100 PRs; 40 commits per PR"


def test_detect_pr_metadata_pages_for_max():
    seen: list[dict] = []
    total = 230

    def handler(request: httpx.Request) -> httpx.Response:
        variables = json.loads(request.content)["variables"]
        seen.append(variables)
        start = int(variables.get("after") or 0)
        stop = min(total, start + variables["limit"])
        nodes = [
            {
                "number": total - i,
                "createdAt": "2026-01-01T00:00:00Z",
                "headRefName": "claude/x" if i == 0 else "main",
                "bodyText": "",
                "author": {"login": "human"},
                "labels": {"nodes": []},
            }
            for i in range(start, stop)
        ]
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "pullRequests": {
                            "pageInfo": {"hasNextPage": stop < total, "endCursor": str(stop)},
                            "nodes": nodes,
                        }
                    }
                }
            },
        )

    result = detect_pr_metadata(make_deps(handler), "octo/repo", PACK, limit=None)
    assert result.status == "ok"
    assert result.stats["prs"] == 230
    assert [call["limit"] for call in seen] == [100, 100, 100]
    assert "commentBodies" not in seen[0]
    assert result.note == "window: all PRs (metadata only)"


def test_estimate_scales_graphql_by_window_pages():
    base = estimate(10, ["author", "pr_metadata"], tokens=1)
    deep = estimate(10, ["author", "pr_metadata"], tokens=1, history_pages=3.0, pr_pages=2.0)
    assert base["graphql_calls"] == 20
    assert deep["graphql_calls"] == 50
    assert deep["graphql_points"] == 10 * 3 + 10 * 3 * 2


def test_git_scan_config_separates_clone_and_pr_depths():
    assert GitScanConfig(depth=300).pr_walk_depth == 300
    config = GitScanConfig(depth=300, pr_depth=50)
    assert (config.pr_walk_depth, config.pr_fetch_depth) == (50, 50)
    full = GitScanConfig(depth=GIT_INFINITE_DEPTH, pr_depth=50)
    # A full clone stays unshallow: the PR fetch carries no depth.
    assert (full.pr_walk_depth, full.pr_fetch_depth) == (50, GIT_INFINITE_DEPTH)


def test_clone_lean_max_depth_clones_full_history(tmp_path, monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(gitio, "run_git", lambda argv, **kw: calls.append(list(argv)) or "")
    gitio.clone_lean("octo/repo", tmp_path / "r", depth=GIT_INFINITE_DEPTH)
    assert not any(part.startswith("--depth") for part in calls[0])
    assert "--filter=blob:none" in calls[0]


def test_pr_fetch_depth_args_drop_depth_for_max():
    assert gitio._pr_fetch_depth_args(100) == ("--depth", "100")
    assert gitio._pr_fetch_depth_args(GIT_INFINITE_DEPTH) == ()
