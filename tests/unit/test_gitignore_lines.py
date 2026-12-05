"""`.gitignore` lines are gitignore patterns, not repository paths (known defect D-18)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from detect.attribution import match_files
from detect.channels import detect_files
from detect.gitignore import gitignore_candidates
from detect.packs import load_pack_file
from discover.pipeline import Deps
from enrich.trees_first import FilePresence

PACK = load_pack_file(Path(__file__).resolve().parents[2] / "packs" / "2026-11-15.json")


def _hits(gitignore: str):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/octo/repo/git/trees/main":
            return httpx.Response(200, json={"sha": "t", "truncated": False, "tree": []})
        if path == "/repos/octo/repo/contents/.gitignore":
            return httpx.Response(200, text=gitignore)
        raise AssertionError(request.url)

    deps = Deps(
        client=httpx.Client(
            transport=httpx.MockTransport(handler), base_url="https://api.github.com"
        ),
        engine=None,
    )
    return detect_files(deps, "octo/repo", PACK, ref="main", fast=True).hits


@pytest.mark.parametrize("line", [".cursor/", ".cursor", "/.cursor", "/.cursor/", "**/.cursor/"])
def test_every_spelling_of_an_ignored_folder_matches_the_same_rule(line):
    rules = {hit.rule_id for hit in _hits(line + "\n")}
    assert rules == {"cursor.baseline.file.cursor"}


def _old_matcher(gitignore: str) -> set[tuple[str, str]]:
    """(rule, line) pairs the pre-D-18 matcher counted: every line read as a path."""
    lines = frozenset(
        line.strip()
        for line in gitignore.splitlines()
        if line.strip() and not line.strip().startswith("#")
    )
    presence = FilePresence("", lines, False, "gitignore")
    return {(hit.rule_id, str(hit.evidence["path"])) for hit in match_files(PACK, presence)}


def _counted(hits) -> set[tuple[str, str]]:
    return {
        (hit.rule_id, hit.evidence["line"])
        for hit in hits
        if not hit.evidence.get("normalized_only")
    }


def test_folder_contents_glob_counts_every_rule_the_old_matcher_counted():
    # ".cursor/*" read as a path matched a rule that its parsed form ".cursor/" does
    # not; that hit must survive, alongside the folder rule.
    hits = _hits(".cursor/*\n")
    assert _counted(hits) == _old_matcher(".cursor/*\n")
    assert "cursor.baseline.file.cursor" in {hit.rule_id for hit in hits}


def test_comment_lines_are_not_evidence():
    assert list(_hits("# .claude/\n")) == []


@pytest.mark.parametrize(
    "line, line_class",
    [
        ("!/CLAUDE.md", "negation"),
        ("!/.claude/skills/", "negation"),
        ("!.claude/settings.json", "negation"),
        (".claude/*.lock", "tool_artifact"),
        (".claude/*.local.json", "tool_artifact"),
        (".claude*", "pattern"),
        ("*.md", "pattern"),
    ],
)
def test_lines_the_parser_cannot_turn_into_a_path_keep_what_the_old_matcher_counted(
    line, line_class
):
    hits = _hits(line + "\n")
    assert _counted(hits) == _old_matcher(line + "\n")
    assert all(hit.evidence["line"] == line for hit in hits)
    assert all(hit.evidence["gitignore_class"] == line_class for hit in hits)


def test_a_negated_tool_file_is_recorded_even_when_the_old_matcher_missed_it():
    # "!.claude/settings.json" names Claude's settings file; held out until labelled.
    hits = _hits("!.claude/settings.json\n")
    held = [hit for hit in hits if hit.evidence.get("normalized_only")]
    assert held
    assert all(hit.metric_eligibility.get("current_presence") is False for hit in held)


def test_every_line_keeps_its_own_hit_when_two_lines_name_the_same_path():
    hits = _hits("CLAUDE.md\n!CLAUDE.md\n")
    assert {hit.evidence["line"] for hit in hits} == {"CLAUDE.md", "!CLAUDE.md"}


def test_double_star_inside_a_pattern_is_read_as_zero_folders():
    candidates = gitignore_candidates(".claude/**/settings.local.json\n")
    assert ".claude/settings.local.json" in candidates


# Lines seen in Rust run #166, including every form PR #6's first parser dropped.
_REAL_LINES = """\
.cursor/*
.claude/*.lock
!/AGENTS.md
!/.claude/skills/
!.claude/CLAUDE.md
!/CLAUDE.md
.claude/*.local.*
.claude/*.local.json
!/.claude/CLAUDE.md
.trae/*
.claude/*.local.md
.claude/skills/*-workspace/
.claude/
CLAUDE.md
.cursor/
/.cursor
**/.claude/settings.local.json
**/CLAUDE.md
.claude/*
AGENTS.md
.codex/
.gemini/
GEMINI.md
.windsurf/
.kiro/
.opencode/
.aider*
.claude/settings.local.json
.github/copilot-instructions.md
.clinerules
"""


def test_parsing_alone_never_changes_what_counts():
    # The headline must count exactly the (rule, line) pairs the old matcher did;
    # anything only the parser finds is stored but held out.
    hits = _hits(_REAL_LINES)
    assert _counted(hits) == _old_matcher(_REAL_LINES)
    held = [hit for hit in hits if hit.evidence.get("normalized_only")]
    assert all(hit.metric_eligibility.get("current_presence") is False for hit in held)


def test_each_hit_carries_its_raw_line_and_class():
    hits = _hits(".claude/worktrees/\nCLAUDE.md\n.cursor/\n")
    by_line = {hit.evidence["line"]: hit.evidence["gitignore_class"] for hit in hits}
    assert by_line == {
        ".claude/worktrees/": "tool_artifact",
        "CLAUDE.md": "instruction_file",
        ".cursor/": "folder",
    }
    assert all(hit.evidence["source"] == "gitignore" for hit in hits)


def test_candidates_map_back_to_their_lines():
    candidates = gitignore_candidates("/.cursor\n.claude/settings.local.json\n")
    # No trailing slash: a file or a folder; the class follows the matched form.
    assert candidates[".cursor"] == ("/.cursor", "instruction_file")
    assert candidates[".cursor/"] == ("/.cursor", "folder")
    assert candidates[".claude/settings.local.json"] == (
        ".claude/settings.local.json",
        "tool_artifact",
    )


def test_nested_instruction_files_are_not_tool_artifacts():
    candidates = gitignore_candidates(".github/copilot-instructions.md\n.claude/worktrees/\n")
    assert candidates[".github/copilot-instructions.md"][1] == "instruction_file"
    assert candidates[".claude/worktrees/"][1] == "tool_artifact"


def test_spellings_the_old_matcher_missed_are_stored_but_not_counted():
    # Recognising "/.cursor" is right, but its precision is unmeasured: it is kept
    # as evidence and held out of the headline until labelling decides.
    [new] = [hit for hit in _hits("/.cursor\n")]
    assert new.evidence["normalized_only"] is True
    assert new.metric_eligibility.get("current_presence") is False
    assert new.metric_eligibility.get("repository_presence") is True


def test_spellings_the_old_matcher_already_matched_still_count():
    [old] = [hit for hit in _hits(".cursor/\n")]
    assert "normalized_only" not in old.evidence
    assert old.metric_eligibility.get("current_presence") is True
