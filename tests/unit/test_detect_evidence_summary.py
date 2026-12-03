"""How the detection page describes one evidence row, and its filter links."""

from __future__ import annotations

from urllib.parse import parse_qs

import pytest

from serve.detect import _detection_filter_href, _evidence_summary


@pytest.mark.parametrize(
    ("evidence", "summary"),
    [
        ({"path": "CLAUDE.md"}, "CLAUDE.md"),
        ({"path": ".cursor/", "source": "gitignore"}, ".cursor/ (hidden via .gitignore)"),
        ({"commit": "a1", "snippet": "Co-Authored-By: Claude"}, "a1: Co-Authored-By: Claude"),
        ({"pr": 7, "commit": "a1", "propagated": True}, "PR #7 → commit a1"),
        ({"pr": 7, "head": "codex/fix"}, "PR #7 branch codex/fix"),
        ({"pr": 7, "label": "ai-generated"}, "PR #7 label ai-generated"),
        ({"pr": 7, "snippet": "Generated with Claude Code"}, "PR #7 body marker"),
        (
            {"pr": 7, "author": "devin-ai-integration[bot]"},
            "PR #7 author devin-ai-integration[bot]",
        ),
        (
            {"login": "coderabbitai[bot]", "number": 9, "role": "reviewer"},
            "reviewer of #9 (coderabbitai[bot])",
        ),
        ({"commit": "c3", "field": "login"}, "commit c3 (login match)"),
        ({"unexpected": "shape"}, '{"unexpected": "shape"}'),
    ],
)
def test_every_evidence_shape_gets_a_plain_summary(evidence, summary):
    assert _evidence_summary(evidence) == summary


def test_unknown_shapes_are_truncated_json():
    assert len(_evidence_summary({"blob": "x" * 500})) == 120


def test_filter_links_keep_only_active_filters():
    empty = {"signal": False, "agent": "", "channel": "", "state": "", "semantics": ""}
    assert _detection_filter_href(2, empty) == "?page=2"
    full = {
        "signal": True,
        "agent": "Claude Code",
        "channel": "file",
        "state": "current",
        "semantics": "configuration",
    }
    query = parse_qs(_detection_filter_href(3, full)[1:])
    assert query == {
        "page": ["3"],
        "signal": ["1"],
        "agent": ["Claude Code"],
        "channel": ["file"],
        "state": ["current"],
        "semantics": ["configuration"],
    }
