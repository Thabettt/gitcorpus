from __future__ import annotations

import pytest

from detect.orchestrator import CHANNELS
from serve.detect_spec import DetectSpecError, parse_detect_spec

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
        ({"windows": {"commits": 0}}, "windows.commits must be an integer between 1 and 1000"),
        ({"windows": {"prs": 1001}}, "windows.prs must be an integer between 1 and 1000"),
        ({"windows": {"issues": True}}, "windows.issues must be an integer between 1 and 1000"),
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
