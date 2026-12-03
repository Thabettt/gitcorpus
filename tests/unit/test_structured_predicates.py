"""Schema-v2 path semantics, literal probe paths and content predicates.

`declared_literal_paths` decides which files a v2 file scan probes directly
with Contents requests, so a path it wrongly admits costs a request per repo
and a path it wrongly drops loses evidence.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from detect.structured import (
    _compile,
    _parse_content,
    _predicate_matches,
    declared_literal_paths,
    path_matches,
)


def _pack(*matches: dict) -> SimpleNamespace:
    rules = [SimpleNamespace(match=match) for match in matches]
    return SimpleNamespace(rules_for=lambda *_channels: rules)


def test_literal_paths_keep_exact_declarations_and_strip_leading_slashes():
    pack = _pack(
        {"path": {"equals": "/CLAUDE.md"}},
        {"path": "^\\.cursorrules$"},
        {"allOf": [{"path": {"regex": "^\\.github/copilot-instructions\\.md$"}}]},
    )
    assert declared_literal_paths(pack) == (
        ".cursorrules",
        ".github/copilot-instructions.md",
        "CLAUDE.md",
    )


def test_literal_paths_expand_yaml_alternation_into_both_spellings():
    pack = _pack({"path": {"regex": "^\\.coderabbit\\.ya?ml$"}})
    assert declared_literal_paths(pack) == (".coderabbit.yaml", ".coderabbit.yml")


def test_literal_paths_reject_anything_that_is_not_one_repository_path():
    pack = _pack(
        {"path": {"regex": "\\.cursor/rules/"}},  # unanchored
        {"path": {"regex": "^\\.github/workflows/.*\\.yml$"}},  # wildcard
        {"path": {"regex": "^(AGENTS|CLAUDE)\\.md$"}},  # alternation
        {"content": {"format": "text"}},  # no path at all
    )
    assert declared_literal_paths(pack) == ()


def test_path_matches_respects_exact_leaf_and_root_anchoring():
    assert path_matches("docs/CLAUDE.md", {"exact_leaf": "CLAUDE.md", "regex": "CLAUDE"})
    assert not path_matches("docs/claude.md", {"exact_leaf": "CLAUDE.md", "regex": "claude"})
    assert path_matches(
        "docs/claude.md",
        {"exact_leaf": "CLAUDE.md", "regex": "claude", "case_sensitive": False},
    )
    assert path_matches("CLAUDE.md", {"equals": "CLAUDE.md", "root": True})
    assert not path_matches("sub/CLAUDE.md", {"regex": "CLAUDE\\.md$", "root": True})


def test_directory_rules_never_match_descendants_unless_asked():
    literal = {"kind": "directory", "equals": ".claude"}
    assert path_matches(".claude", literal)
    assert not path_matches(".claude/settings.json", literal)
    assert path_matches(".claude/settings.json", {**literal, "descendants": True})

    by_regex = {"kind": "directory", "regex": "\\.cursor", "descendants": True}
    assert path_matches(".cursor/rules/style.mdc", by_regex)
    assert not path_matches("src/cursor.rs", by_regex)


def test_path_matches_is_case_sensitive_by_default_and_needs_a_spec():
    assert not path_matches("agents.md", {"equals": "AGENTS.md"})
    assert path_matches("agents.md", {"equals": "AGENTS.md", "case_sensitive": False})
    assert path_matches("windows\\style\\AGENTS.md", {"regex": "style/AGENTS\\.md$"})
    assert not path_matches("AGENTS.md", {})


def test_overlong_regexes_are_refused():
    with pytest.raises(ValueError, match="2000-character"):
        _compile("a" * 2001, case_sensitive=True)


def test_workflow_and_image_predicates_search_every_nested_value():
    workflow = {"jobs": {"review": {"steps": [{"uses": "anthropics/claude-code-action@v1"}]}}}
    assert _predicate_matches(
        workflow, "", {"type": "workflow_uses", "regex": "anthropics/claude-code-action@.+"}
    )
    assert not _predicate_matches(
        workflow, "", {"type": "workflow_uses", "equals": "openai/codex-action@v1"}
    )
    compose = {"services": {"agent": {"image": "ghcr.io/all-hands-ai/openhands:0.9"}}}
    assert _predicate_matches(
        compose, "", {"type": "container_image", "equals": "ghcr.io/all-hands-ai/openhands:0.9"}
    )
    # Neither equals nor regex: a bare type never matches.
    assert not _predicate_matches(compose, "", {"type": "container_image"})


def test_path_predicates_cover_exists_equals_prefix_contains_and_regex():
    doc = {"model": "claude-sonnet", "tools": ["edit", "bash"], "env": {"API": "x"}}
    assert _predicate_matches(doc, "", {"path": "$.model", "starts_with": "claude"})
    assert _predicate_matches(doc, "", {"json_path": "$.model", "equals": "claude-sonnet"})
    assert not _predicate_matches(doc, "", {"path": "$.model", "equals": "gpt"})
    assert _predicate_matches(doc, "", {"yaml_path": "$.tools", "contains": "bash"})
    assert not _predicate_matches(doc, "", {"path": "$.tools", "contains": "web"})
    assert _predicate_matches(doc, "", {"toml_path": "$.env", "contains": "API"})
    assert not _predicate_matches(doc, "", {"path": "$.env", "contains": "SECRET"})
    assert not _predicate_matches(doc, "", {"path": "$.model", "contains": "gpt"})
    assert _predicate_matches(doc, "", {"path": "$.model", "exists": True})
    assert not _predicate_matches(doc, "", {"path": "$.missing", "exists": True})
    assert not _predicate_matches(doc, "", {"path": "$.missing"})
    assert not _predicate_matches(doc, "", {"path": "model"})  # not a $. path
    assert _predicate_matches(doc, "", {"path": "$.model", "regex": "sonnet"})
    assert not _predicate_matches(
        doc, "", {"path": "$.model", "regex": "sonnet", "mode": "fullmatch"}
    )
    assert _predicate_matches(
        doc,
        "",
        {"path": "$.model", "regex": "CLAUDE-.*", "mode": "fullmatch", "case_sensitive": False},
    )
    assert not _predicate_matches(doc, "", {"path": "$.model", "regex": "^gpt"})


def test_text_predicates_read_the_raw_file():
    text = "# Rules\nAlways run cargo test.\n"
    assert _predicate_matches(None, text, {"type": "text", "contains": "cargo test"})
    assert not _predicate_matches(None, text, {"type": "text", "contains": "npm"})


def test_parse_content_supports_declared_formats_only():
    assert _parse_content('{"a": 1}', {"format": "json"}) == {"a": 1}
    assert _parse_content("a: 1\n", {"format": "yaml"}) == {"a": 1}
    assert _parse_content("a = 1\n", {"format": "TOML"}) == {"a": 1}
    assert _parse_content("plain", {}) == "plain"
    with pytest.raises(ValueError, match="unsupported declared content format"):
        _parse_content("x", {"format": "ini"})
