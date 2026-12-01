"""Regression tests for trace pack 2026-12-01 (2026-11-15 with corrections only).

Background: docs/findings/2026-11-29-product-attribution-within-families.md.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "packs" / "2026-12-01.json"
PREVIOUS = ROOT / "packs" / "2026-11-15.json"
SOURCE = ROOT / "packs" / "sources" / "2026-12-01"


def _doc(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _gate():
    return _module("check_trace_pack", ROOT / "scripts" / "check_trace_pack.py")


def _rules(doc: dict) -> dict[str, dict]:
    return {rule["id"]: rule for rule in doc["rules"]}


def test_source_rebuilds_the_committed_catalogue():
    builder = _module(
        "build_trace_pack_2026_12_01", ROOT / "scripts" / "build_trace_pack_2026_12_01.py"
    )
    previous = _doc(ROOT / "packs" / "sources" / "2026-11-15" / "catalogue.json")
    catalogue, _log = builder.build(previous)
    assert catalogue == _doc(SOURCE / "catalogue.json")


def test_pack_file_matches_its_source():
    from detect.packs import build_pack_from_dir, pack_to_document

    built = pack_to_document(build_pack_from_dir(SOURCE, version="2026-12-01"))
    assert built == _doc(PACK)


def test_no_rule_added_removed_or_renamed():
    new, old = _doc(PACK), _doc(PREVIOUS)
    assert [r["id"] for r in new["rules"]] == [r["id"] for r in old["rules"]]
    assert [r["id"] for r in new["rejections"]] == [r["id"] for r in old["rejections"]]


def test_corrections_are_the_reviewed_forty():
    new, old = _rules(_doc(PACK)), _rules(_doc(PREVIOUS))
    changed = {rule_id for rule_id in new if new[rule_id] != old[rule_id]}
    assert len(changed) == 40
    logged = {entry["rule"] for entry in _doc(PACK)["catalogue"]["corrections"]}
    assert changed == logged


def test_consistency_gate_passes_now_and_flags_the_old_pack():
    gate = _gate()
    assert gate.consistency_checks(_doc(PACK)) == []
    errors = gate.consistency_checks(_doc(PREVIOUS))
    assert sum("rolls up to aider" in e for e in errors) == 17
    assert sum("in retired family" in e for e in errors) == 13
    assert sum("both match" in e for e in errors) == 9


def test_rollups_point_at_own_family():
    for rule in _doc(PACK)["rules"]:
        assert rule["lineage"]["rollup_family"] in (None, rule["family_id"]), rule["id"]


@pytest.mark.parametrize(
    "rule_id",
    ["cursor.legacy-rules", "cursor.baseline.file.cursorrules", "openhands.legacy-skills"],
)
def test_deprecated_rules_count_as_configuration(rule_id):
    rule = _rules(_doc(PACK))[rule_id]
    assert rule["lifecycle"]["status"] == "deprecated"
    assert rule["semantics"]["evidence"] == "configuration"
    assert rule["semantics"]["counts_as_current_presence"] is True
    assert rule["semantics"]["counts_as_historical_attribution"] is False
    # The panel's legacy-marker box keys on this exact note.
    assert "Legacy marker present" not in (rule["note"] or "")


@pytest.fixture
def pack():
    from detect.packs import load_pack_file

    return load_pack_file(PACK)


def _file_hits(pack, path):
    from detect.attribution import match_files
    from enrich.trees_first import FilePresence

    presence = FilePresence("o/r", frozenset([path]), False, "tree")
    return [hit for hit in match_files(pack, presence) if hit.is_positive]


@pytest.mark.parametrize("path", [".cursorrules", "apps/web/.cursorrules"])
def test_cursorrules_is_current_and_never_legacy(pack, path):
    hits = [h for h in _file_hits(pack, path) if h.family_id == "cursor"]
    assert hits
    assert {h.rule_lifecycle for h in hits} == {"deprecated"}
    assert all(h.is_current and not h.is_historical for h in hits)
    assert all(h.explanatory_note != "Legacy marker present; current use unknown" for h in hits)


@pytest.mark.parametrize(
    ("path", "lifecycle"),
    [
        (".openhands/skills/review.md", "deprecated"),
        ("pkg/.openhands/microagents/repo.md", "deprecated"),
        (".openhands/hooks.json", "current"),
        (".openhands/setup.sh", "current"),
    ],
)
def test_openhands_paths_have_one_status(pack, path, lifecycle):
    hits = [h for h in _file_hits(pack, path) if h.family_id == "openhands"]
    assert hits
    assert {h.rule_lifecycle for h in hits} == {lifecycle}


@pytest.mark.parametrize(
    ("path", "family"),
    [(".serena/project.yml", "serena"), (".specify/memory/constitution.md", "speckit")],
)
def test_adjacent_families_are_filed_under_themselves(pack, path, family):
    hits = _file_hits(pack, path)
    assert {h.family_id for h in hits} == {family}


def test_retired_family_baseline_rule_is_history_only(pack):
    hits = [h for h in _file_hits(pack, ".brokk/notes.md") if h.family_id == "brokk"]
    assert hits
    assert {h.rule_lifecycle for h in hits} == {"retired"}
    assert all(h.is_historical and not h.metric_eligibility["current_presence"] for h in hits)
