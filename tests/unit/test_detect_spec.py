from __future__ import annotations

import pytest

from detect.orchestrator import CHANNELS
from serve.detect_spec import DetectSpecError, detect_spec_to_dict, parse_detect_spec

BASE = {
    "version": 1,
    "kind": "detect",
    "source_run_id": 7,
    "pack_version": "test-pack",
    "agents": None,
    "channels": ["file"],
    "limit": None,
    "windows": {"commits": 100, "prs": 100, "issues": 100},
}


def test_detect_spec_rejects_a_non_object():
    with pytest.raises(DetectSpecError) as rejected:
        parse_detect_spec(["kind", "detect"])  # type: ignore[arg-type]
    assert rejected.value.errors == ("detect spec must be an object",)
    assert rejected.value.hints == ()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"kind": "find"}, "kind must be 'detect'"),
        ({"source_run_id": 0}, "source_run_id must be a positive integer"),
        ({"source_run_id": True}, "source_run_id must be a positive integer"),
        ({"source_run_id": "7"}, "source_run_id must be a positive integer"),
        ({"pack_version": ""}, "pack_version is required"),
        ({"pack_version": None}, "pack_version is required"),
        ({"agents": []}, "agents must be null or a non-empty list of agent names"),
        ({"agents": ["Claude Code", ""]}, "agents must be null or a non-empty list of agent names"),
        ({"agents": "Claude Code"}, "agents must be null or a non-empty list of agent names"),
        ({"channels": []}, "channels must be a non-empty list"),
        ({"channels": "file"}, "channels must be a non-empty list"),
        ({"limit": 0}, "limit must be null or a positive integer"),
        ({"limit": False}, "limit must be null or a positive integer"),
        (
            {"windows": {"commits": 0}},
            "windows.commits must be an integer between 1 and 100000 or null (max)",
        ),
        (
            {"windows": {"prs": 100_001}},
            "windows.prs must be an integer between 1 and 100000 or null (max)",
        ),
        ({"windows": {"issues": True}}, "windows.issues must be an integer between 1 and 100000"),
        ({"windows": {"issues": None}}, "windows.issues must be an integer between 1 and 100000"),
        (
            {"windows": {"pr_commits": "max"}},
            "windows.pr_commits must be an integer between 1 and 100000 or null (max)",
        ),
        (
            {"clone": {"depth": 0}},
            "clone.depth must be an integer between 1 and 100000 or null (max)",
        ),
        ({"clone": "deep"}, "clone must be an object"),
    ],
)
def test_detect_spec_rejects_each_invalid_field(overrides, expected):
    with pytest.raises(DetectSpecError) as rejected:
        parse_detect_spec({**BASE, **overrides})
    assert rejected.value.errors == (expected,)


def test_detect_spec_reports_unknown_channels_with_the_allowed_set():
    with pytest.raises(DetectSpecError) as rejected:
        parse_detect_spec({**BASE, "channels": ["file", "telepathy", "carrier_pigeon"]})
    assert rejected.value.errors == ("unknown channels: ['carrier_pigeon', 'telepathy']",)
    assert rejected.value.hints == (f"channels must be a subset of: {', '.join(CHANNELS)}",)


def test_detect_spec_collects_every_error_in_one_pass():
    with pytest.raises(DetectSpecError) as rejected:
        parse_detect_spec({"kind": "detect", "source_run_id": -1, "channels": []})
    assert rejected.value.errors == (
        "source_run_id must be a positive integer",
        "pack_version is required",
        "channels must be a non-empty list",
    )
    assert str(rejected.value) == "; ".join(rejected.value.errors)
    assert rejected.value.hints == (
        f"channels must be a non-empty subset of: {', '.join(CHANNELS)}",
    )


def test_detect_spec_accepts_explicit_agents_limit_and_partial_windows():
    spec = parse_detect_spec(
        {
            **BASE,
            "agents": ["Codex", "Claude Code"],
            "limit": 25,
            "windows": {"commits": 500},
        }
    )
    assert spec.agents == frozenset({"Codex", "Claude Code"})
    assert spec.limit == 25
    assert dict(spec.windows) == {"commits": 500, "prs": 100, "issues": 100}
    assert spec.source == "api"
    assert (spec.clone_depth, spec.clone_keep) == (100, False)


def test_detect_spec_accepts_max_windows_as_null():
    spec = parse_detect_spec(
        {
            **BASE,
            "windows": {"commits": None, "prs": None, "issues": 100, "pr_commits": None},
            "clone": {"depth": None, "keep": False},
            "source": "git",
        }
    )
    assert dict(spec.windows) == {"commits": None, "prs": None, "issues": 100}
    assert spec.clone_depth is None
    assert spec.pr_commit_depth is None


def test_detect_spec_per_pr_depth_defaults_keep_older_behaviour():
    api = parse_detect_spec(BASE)
    git = parse_detect_spec({**BASE, "source": "git", "clone": {"depth": 400}})
    assert api.pr_commit_depth == 100
    # Older git specs walked each PR as deep as the clone.
    assert git.pr_commit_depth == 400


def test_detect_spec_round_trip_writes_pr_commits_only_when_chosen():
    plain = parse_detect_spec({**BASE, "source": "git", "clone": {"depth": 400}})
    assert "pr_commits" not in detect_spec_to_dict(plain)["windows"]
    chosen = parse_detect_spec(
        {**BASE, "windows": {**BASE["windows"], "pr_commits": 250}, "source": "api"}
    )
    doc = detect_spec_to_dict(chosen)
    assert doc["windows"]["pr_commits"] == 250
    assert parse_detect_spec(doc) == chosen
    unbounded = parse_detect_spec({**BASE, "windows": {"pr_commits": None}})
    assert detect_spec_to_dict(unbounded)["windows"]["pr_commits"] is None
