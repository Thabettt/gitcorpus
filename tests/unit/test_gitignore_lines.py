"""`.gitignore` lines are gitignore patterns, not repository paths (known defect D-18)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from detect.channels import detect_files
from detect.gitignore import gitignore_candidates
from detect.packs import load_pack_file
from discover.pipeline import Deps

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


def test_folder_contents_glob_is_the_folder_not_a_second_rule():
    rules = [hit.rule_id for hit in _hits(".cursor/*\n")]
    assert rules == ["cursor.baseline.file.cursor"]


@pytest.mark.parametrize("line", ["!.claude/settings.json", ".claude*", "*.md", "# .claude/"])
def test_negations_and_open_globs_are_not_evidence(line):
    assert list(_hits(line + "\n")) == []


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
