"""PR-body rules in `match_pr_metadata`.

Schema-v2 packs declare PR-body rules (`body_regex` / `body_contains`) on the
`pr_author` channel; schema-v1 packs rely on one hard-coded Codex marker.
"""

from __future__ import annotations

from pathlib import Path

from detect.attribution import CODEX_PR_BODY_MARKER, match_pr_metadata
from detect.packs import load_pack_file

ROOT = Path(__file__).resolve().parents[2]
V2 = load_pack_file(ROOT / "packs" / "2026-11-15.json")
V1 = load_pack_file(ROOT / "packs" / "2026-10-19.json")

CLAUDE_BODY = "Fixes the parser.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)"
CODEX_BODY = "Task: https://chatgpt.com/codex/tasks/task_e_123"


def _pr(body: str, number: int = 7) -> dict:
    return {"number": number, "headRefName": "", "labels": [], "body": body}


def _body_hits(hits):
    return [hit for hit in hits if "snippet" in hit.evidence]


def test_v2_body_rules_attribute_claude_code_and_codex_pull_requests():
    hits = _body_hits(match_pr_metadata(V2, [_pr(CLAUDE_BODY, 1), _pr(CODEX_BODY, 2)]))
    by_agent = {hit.agent: hit for hit in hits}
    assert set(by_agent) == {"Claude Code", "Codex"}
    assert by_agent["Claude Code"].evidence["pr"] == 1
    assert by_agent["Claude Code"].rule_id is not None
    assert by_agent["Codex"].evidence == {
        "pr": 2,
        "snippet": "https://chatgpt.com/codex/tasks",
    }


def test_v2_replaces_the_hard_coded_codex_marker_with_its_scoped_rule():
    hits = _body_hits(match_pr_metadata(V2, [_pr(CODEX_PR_BODY_MARKER)]))
    # Only the scoped rule may fire; the v1 compatibility marker stays off.
    assert all(hit.rule_id is not None for hit in hits)


def test_selected_agents_limit_which_body_rules_run():
    hits = _body_hits(match_pr_metadata(V2, [_pr(CLAUDE_BODY + "\n" + CODEX_BODY)], {"Codex"}))
    assert {hit.agent for hit in hits} == {"Codex"}


def test_a_body_without_markers_produces_no_body_hits():
    assert _body_hits(match_pr_metadata(V2, [_pr("Refactor the CLI arguments.")])) == []


def test_v1_packs_use_the_hard_coded_codex_marker():
    hits = _body_hits(match_pr_metadata(V1, [_pr(f"See {CODEX_PR_BODY_MARKER}")]))
    assert [(hit.agent, hit.rule_id) for hit in hits] == [("Codex", None)]
    assert _body_hits(match_pr_metadata(V1, [_pr(CODEX_PR_BODY_MARKER)], {"Cursor"})) == []
