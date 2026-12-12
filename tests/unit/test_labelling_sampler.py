"""The labelling tool's fixes (known defects L-1 to L-6).

Sampling, rater sheets, scoring, agreement and pack write-back for the
precision protocol: AI labeller plus a blind human audit.
"""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location(
        "trace_pack_validation_sample", ROOT / "scripts" / "trace_pack_validation_sample.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _candidates(n_sole: int, n_corroborated: int, *, stratum: str = "V2") -> list[dict]:
    rows = []
    for index in range(n_sole + n_corroborated):
        rows.append(
            {
                "stratum": stratum,
                "family": "Codex",
                "channel": "branch",
                "rule_id": "codex.branch",
                "source": "pr",
                "repo": f"owner{index}/repo{index}",
                "evidence": {"pr": index, "head": "codex/x"},
                "sole": index < n_sole,
                "line_class": "",
            }
        )
    return rows


# --- L-6: a seed nobody can shop for -----------------------------------------------


def test_stratum_seed_is_derived_from_the_public_pulse(tool):
    a = tool.stratum_seed("pulseA", "rust", "V2")
    assert a == tool.stratum_seed("pulseA", "rust", "V2")
    assert a != tool.stratum_seed("pulseB", "rust", "V2")
    assert a != tool.stratum_seed("pulseA", "rust", "V3")


# --- L-4: sole vs corroborated, caps and reserve --------------------------------


def test_allocation_takes_40_sole_and_20_corroborated_plus_reserve(tool):
    rows = tool.allocate(_candidates(100, 100), pulse="p", stack="rust")
    main = [row for row in rows if not row["reserve"]]
    assert sum(row["substratum"] == "sole" for row in main) == 40
    assert sum(row["substratum"] == "corroborated" for row in main) == 20
    assert sum(row["reserve"] for row in rows) == 12  # 20% reserve, drawn in order


def test_allocation_fills_from_corroborated_when_sole_is_short(tool):
    rows = tool.allocate(_candidates(10, 100), pulse="p", stack="rust")
    main = [row for row in rows if not row["reserve"]]
    assert sum(row["substratum"] == "sole" for row in main) == 10
    assert sum(row["substratum"] == "corroborated" for row in main) == 50


def test_allocation_caps_one_repo_per_stratum_and_three_per_owner(tool):
    rows = _candidates(60, 0)
    for row in rows:
        row["repo"] = "same-owner/" + row["repo"].split("/")[1]
    rows += [dict(rows[0])]  # duplicate repo
    drawn = [row for row in tool.allocate(rows, pulse="p", stack="rust") if not row["reserve"]]
    assert len({row["repo"] for row in drawn}) == len(drawn)
    assert len(drawn) == 3  # one owner, at most three repos per stratum


def test_allocation_records_population_for_weighting(tool):
    rows = tool.allocate(_candidates(70, 30), pulse="p", stack="rust")
    sole = next(row for row in rows if row["substratum"] == "sole")
    assert sole["population"] == 70


def test_gitignore_stratum_is_allocated_by_line_type(tool):
    rows = _candidates(90, 0, stratum="V1")
    for index, row in enumerate(rows):
        row["source"] = "gitignore"
        row["line_class"] = ["folder", "folder", "tool_artifact"][index % 3]
    main = [row for row in tool.allocate(rows, pulse="p", stack="rust") if not row["reserve"]]
    sole = [row for row in main if row["substratum"] == "sole"]
    by_class = {
        cls: sum(row["line_class"] == cls for row in sole) for cls in ("folder", "tool_artifact")
    }
    # No corroborated hits exist, so sole hits fill the stratum's 60.
    assert sum(by_class.values()) == 60
    assert by_class["tool_artifact"] >= 5
    assert by_class["folder"] > by_class["tool_artifact"]


def test_allocation_is_reproducible_from_the_pulse(tool):
    first = tool.allocate(_candidates(100, 100), pulse="p", stack="rust")
    second = tool.allocate(_candidates(100, 100), pulse="p", stack="rust")
    other = tool.allocate(_candidates(100, 100), pulse="q", stack="rust")
    assert [r["repo"] for r in first] == [r["repo"] for r in second]
    assert [r["repo"] for r in first] != [r["repo"] for r in other]


# --- L-5: where the rater looks ---------------------------------------------------


def test_locations_lead_to_the_evidence(tool):
    loc = tool.location
    assert loc("o/r", "branch", {"pr": 7, "head": "codex/x"}, "2026-11-15") == (
        "https://github.com/o/r/pull/7"
    )
    assert loc(
        "o/r", "pr_metadata", {"pr": 7, "commit": "c1", "propagated": True}, "2026-11-15"
    ) == ("https://github.com/o/r/pull/7")
    assert loc("o/r", "commit_trailer", {"commit": "c1"}, "2026-11-15") == (
        "https://github.com/o/r/commit/c1"
    )
    assert loc("o/r", "file", {"source": "gitignore", "path": ".claude/"}, "2026-11-15") == (
        "https://github.com/o/r/commits/HEAD/.gitignore?until=2026-11-15"
    )
    assert loc("o/r", "file", {"source": "tree", "path": "CLAUDE.md"}, "2026-11-15") == (
        "https://github.com/o/r/commits/HEAD/CLAUDE.md?until=2026-11-15"
    )


def test_rater_sheet_withholds_the_detector_call_and_shuffles(tool, tmp_path):
    manifest = tool.allocate(_candidates(60, 0), pulse="p", stack="rust")
    sheet, key = tool.rater_sheet(manifest, rater_id="human-1", pulse="p")
    assert {"stratum", "substratum", "rule_id", "family", "population"} & set(sheet[0]) == set()
    assert {"item_id", "repo", "where", "rater_id", "label", "started_at"} <= set(sheet[0])
    shown = [row["item_id"] for row in tool.unblind(sheet, key)]
    assert shown != [row["item_id"] for row in manifest[: len(sheet)]]


# --- L-8: sheets that reveal neither the stratum nor the decoys --------------------


def _pilot_audit(tool) -> list[dict]:
    manifest = tool.allocate(_candidates(100, 100), pulse="p", stack="rust")
    decoys = [
        {"repo": f"d/r{i}", "channel": "file", "evidence": {"source": "tree", "path": "AGENTS.md"}}
        for i in range(20)
    ]
    return tool.audit_sample(
        manifest,
        groups={"V2": "V"},
        decoys=decoys,
        pulse="p",
        stack="rust",
        sizes={"V": 20, "D": 5},
    )


def test_rater_sheet_ids_are_opaque_and_the_key_maps_them_back(tool):
    audit = _pilot_audit(tool)
    sheet, key = tool.rater_sheet(audit, rater_id="human-1", pulse="p")
    ids = [row["item_id"] for row in sheet]
    assert sorted(ids) == [f"R{n:03d}" for n in range(1, len(audit) + 1)]
    telltales = ("rust:", ":D:", "V2", "sole", "corroborated", "decoy")
    assert [v for row in sheet for v in row.values() if any(t in str(v) for t in telltales)] == []
    assert {row["opaque_id"] for row in key} == set(ids)
    assert {row["item_id"] for row in key} == {row["item_id"] for row in audit}
    assert {row["sheet"] for row in key} == {"human-1"}


def test_unblind_maps_each_raters_ids_back_although_they_collide(tool):
    manifest = tool.allocate(_candidates(30, 0), pulse="p", stack="rust")
    ai_sheet, ai_key = tool.rater_sheet(manifest, rater_id="ai", pulse="p")
    human_sheet, human_key = tool.rater_sheet(manifest, rater_id="human-1", pulse="p")
    keys = ai_key + human_key
    main_ids = {row["item_id"] for row in manifest if not row["reserve"]}
    assert {row["item_id"] for row in tool.unblind(ai_sheet, keys)} == main_ids
    assert {row["item_id"] for row in tool.unblind(human_sheet, keys)} == main_ids
    ai_map = {row["opaque_id"]: row["item_id"] for row in ai_key}
    human_map = {row["opaque_id"]: row["item_id"] for row in human_key}
    assert ai_map.keys() == human_map.keys() and ai_map != human_map
    with pytest.raises(KeyError):
        tool.unblind(ai_sheet, human_key)


def test_decoy_link_shapes_flags_decoys_that_stand_out(tool):
    audit = _pilot_audit(tool)
    assert tool.decoy_link_shapes(audit) == ["commits"]
    file_item = {
        "audit_group": "V",
        "where": "https://github.com/o/r/commits/HEAD/CLAUDE.md?until=2026-11-15",
    }
    assert tool.decoy_link_shapes([*audit, file_item]) == []


# --- L-3: unsure is reported both ways -------------------------------------------


def _write(path: Path, rows: list[dict]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=sorted({k for row in rows for k in row}))
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_score_reports_unsure_excluded_and_as_false(tool, tmp_path):
    rows = [{"stratum": "V2", "rule_id": "codex.branch", "label": "real"}] * 8
    rows += [{"stratum": "V2", "rule_id": "codex.branch", "label": "none"}] * 2
    rows += [{"stratum": "V2", "rule_id": "codex.branch", "label": "unsure"}] * 2
    rows += [{"stratum": "V2", "rule_id": "codex.branch", "label": "gone"}]
    [item] = tool.score_sheet(_write(tmp_path / "s.csv", rows))
    assert item["n"] == 10 and item["precision"] == 0.8
    assert item["n_conservative"] == 12 and item["precision_conservative"] == round(8 / 12, 4)
    assert item["unsure"] == 2 and item["gone"] == 1


def test_score_weights_sole_and_corroborated_by_population(tool, tmp_path):
    rows = [
        {
            "stratum": "V2",
            "rule_id": "codex.branch",
            "substratum": "sole",
            "population": "80",
            "label": "real" if i < 20 else "none",
        }
        for i in range(40)
    ]
    rows += [
        {
            "stratum": "V2",
            "rule_id": "codex.branch",
            "substratum": "corroborated",
            "population": "20",
            "label": "real",
        }
        for _ in range(20)
    ]
    [item] = tool.score_sheet(_write(tmp_path / "w.csv", rows))
    assert item["by_substratum"]["sole"]["precision"] == 0.5
    assert item["weighted_precision"] == round(0.8 * 0.5 + 0.2 * 1.0, 4)
    assert item["gate"] == "corroborating"  # the sole sub-stratum decides


# --- agreement between the AI labeller and the human audit ------------------------


def test_agreement_reports_kappa_ac1_and_direction(tool):
    ai = {str(i): "real" for i in range(10)}
    human = dict(ai)
    human["0"] = "none"  # AI said real, human did not
    human["1"] = "gone"  # timing, not judgement: dropped
    result = tool.agreement(ai, human)
    assert result["n"] == 9
    assert result["percent_agreement"] == round(8 / 9, 4)
    assert result["ai_real_human_not"] == 1 and result["human_real_ai_not"] == 0
    assert result["dropped_gone"] == 1
    assert "kappa" in result and "ac1" in result


# --- L-1, L-2: write-back that can't overwrite or launder pooled figures ----------


def _rule(rule_id: str, cls: str = "strong") -> dict:
    return {
        "id": rule_id,
        "confidence": {"class": cls},
        "provenance": {"validation": {"status": "unvalidated"}},
    }


def _score(stratum: str, rule_ids: list[str], source: str, low: float, gate: str) -> dict:
    return {
        "stratum": stratum,
        "rule_ids": rule_ids,
        "source": source,
        "n": 60,
        "tp": 50,
        "precision": 0.83,
        "ci95": [low, 0.9],
        "gate": gate,
        "sheet": "s.csv",
    }


def test_apply_keeps_each_evidence_source_separately(tool):
    catalogue = {"version": "a", "rules": [_rule("claude.project-tree", "corroborating")]}
    scores = [
        _score("H1", ["claude.project-tree"], "tree", 0.95, "strong"),
        _score("V1", ["claude.project-tree"], "gitignore", 0.40, "corroborating"),
    ]
    updated, _report = tool.apply_scores(catalogue, scores, "b")
    [rule] = updated["rules"]
    by_source = rule["provenance"]["validation"]["by_source"]
    assert set(by_source) == {"tree", "gitignore"}
    assert rule["confidence"]["class"] == "strong"  # committed files decide the class


def test_apply_refuses_a_rule_scored_twice_for_one_source(tool):
    catalogue = {"version": "a", "rules": [_rule("x")]}
    scores = [
        _score("A", ["x"], "tree", 0.95, "strong"),
        _score("B", ["x"], "tree", 0.5, "corroborating"),
    ]
    with pytest.raises(ValueError, match="more than one stratum"):
        tool.apply_scores(catalogue, scores, "b")


def test_apply_writes_pooled_figures_as_pooled_not_measured(tool):
    catalogue = {"version": "a", "rules": [_rule("a1"), _rule("a2")]}
    scores = [_score("other|file", ["a1", "a2"], "tree", 0.5, "corroborating")]
    updated, report = tool.apply_scores(catalogue, scores, "b")
    for rule in updated["rules"]:
        assert rule["provenance"]["validation"]["status"] == "pooled"
        assert rule["confidence"]["class"] == "strong"  # unchanged by a pooled figure
    assert report == []


def test_apply_never_changes_a_class_without_decided_labels(tool):
    catalogue = {"version": "a", "rules": [_rule("x", "strong")]}
    empty = _score("A", ["x"], "tree", 0.0, "corroborating")
    empty.update(n=0, tp=0, precision=None)
    updated, report = tool.apply_scores(catalogue, [empty], "b")
    assert updated["rules"][0]["confidence"]["class"] == "strong"
    assert report == []


def test_apply_refuses_a_stratum_that_mixes_evidence_sources(tool):
    catalogue = {"version": "a", "rules": [_rule("x")]}
    with pytest.raises(ValueError, match="mixes evidence sources"):
        tool.apply_scores(catalogue, [_score("A", ["x"], "gitignore,tree", 0.9, "strong")], "b")


def test_file_locations_are_url_encoded(tool):
    url = tool.location("o/r", "file", {"source": "tree", "path": "docs/My Notes.md"}, "")
    assert url == "https://github.com/o/r/commits/HEAD/docs/My%20Notes.md"


# --- the engineered audit sample (protocol §4) -------------------------------------


def _manifest(tool, strata: dict[str, str]) -> list[dict]:
    rows = []
    for stratum in strata:
        rows += _candidates(80, 40, stratum=stratum)
        for row in rows[-120:]:
            row["repo"] = f"{stratum}-{row['repo']}"
    return tool.allocate(rows, pulse="p", stack="rust")


def test_audit_sample_is_50_vague_25_headline_10_clear_cut_15_decoys(tool):
    groups = {"V1": "V", "V2": "V", "V3": "V", "V4": "V", "H1": "H", "H2": "H", "C1": "C"}
    manifest = _manifest(tool, groups)
    decoys = [
        {"repo": f"d/r{i}", "channel": "file", "evidence": {"source": "tree", "path": "AGENTS.md"}}
        for i in range(40)
    ]
    audit = tool.audit_sample(manifest, groups=groups, decoys=decoys, pulse="p", stack="rust")
    by_group = {g: [r for r in audit if r["audit_group"] == g] for g in "VHCD"}
    assert [len(by_group[g]) for g in "VHCD"] == [50, 25, 10, 15]
    vague_sole = sum(r["substratum"] == "sole" for r in by_group["V"])
    assert vague_sole > len(by_group["V"]) / 2  # about two thirds single-source
    assert not any(r.get("reserve") for r in audit)
    assert len({r["item_id"] for r in audit}) == len(audit)
    assert all(r["where"].startswith("https://github.com/d/") for r in by_group["D"])


def test_pilot_audit_takes_20_items_13_single_source_and_5_decoys(tool):
    manifest = tool.allocate(_candidates(100, 100), pulse="p", stack="rust")
    decoys = [
        {"repo": f"d/r{i}", "channel": "file", "evidence": {"source": "tree", "path": "AGENTS.md"}}
        for i in range(20)
    ]
    audit = tool.audit_sample(
        manifest,
        groups={"V2": "V"},
        decoys=decoys,
        pulse="p",
        stack="rust",
        sizes={"V": 20, "D": 5},
    )
    vague = [row for row in audit if row["audit_group"] == "V"]
    assert len(vague) == 20 and sum(row["substratum"] == "sole" for row in vague) == 13
    assert sum(row["audit_group"] == "D" for row in audit) == 5


# --- building candidates from stored rows (review strata, family names) ------------


def _stored(repo, family, rule_id, *, channel="branch", source="branch", semantics="activity"):
    return {
        "family": family,
        "channel": channel,
        "rule_id": rule_id,
        "source": source,
        "repo": repo,
        "evidence": {"pr": 1},
        "line_class": "",
        "semantics": semantics,
        "run_id": 166,
        "pack_version": "2026-11-15",
    }


def test_build_candidates_keeps_review_out_unless_a_stratum_asks_for_it(tool):
    rows = [
        _stored("o/a", "Codex", "codex.branch"),
        _stored(
            "o/a", "Codex", "codex.review", channel="pr_metadata", semantics="review_participation"
        ),
        _stored(
            "o/b",
            "CodeRabbit",
            "coderabbit.review",
            channel="pr_metadata",
            semantics="review_participation",
        ),
    ]
    groups = {
        "strata": {
            "V2": {"rule_ids": ["codex.branch"]},
            "R1": {"rule_ids": ["coderabbit.review"], "review": True},
        }
    }
    candidates = tool.build_candidates(rows, groups, headline_names=None)
    by_stratum = {row["stratum"]: row for row in candidates}
    assert set(by_stratum) == {"V2", "R1"}
    # Codex review does not corroborate the branch: the branch stays single-source.
    assert by_stratum["V2"]["sole"] is True


def test_build_candidates_filters_families_by_name(tool):
    # Under pack 2026-11-15 adjacent families carry family_id 'aider'; names are right.
    rows = [
        _stored("o/a", "Serena", "serena.dir", channel="file", source="gitignore"),
        _stored("o/b", "Claude Code", "claude.project", channel="file", source="gitignore"),
    ]
    candidates = tool.build_candidates(rows, None, headline_names=frozenset({"Claude Code"}))
    assert [row["family"] for row in candidates] == ["Claude Code"]


def test_headline_names_come_from_the_pack_categories(tool):
    from detect.packs import load_pack_file

    pack = load_pack_file(ROOT / "packs" / "2026-11-15.json")
    names = tool.headline_names(pack)
    assert "Claude Code" in names and "Serena" not in names and "Generic" not in names


def test_audit_only_strata_draw_a_small_sample(tool):
    rows = tool.allocate(
        _candidates(100, 100, stratum="C1"), pulse="p", stack="rust", stratum_sizes={"C1": 10}
    )
    assert sum(not row["reserve"] for row in rows) == 10


def test_manifest_carries_run_and_pack(tool):
    assert {"run_id", "pack_version"} <= set(tool.MANIFEST_COLUMNS)


# --- reporting ---------------------------------------------------------------------


def test_score_breaks_gitignore_strata_down_by_line_type(tool, tmp_path):
    rows = [
        {
            "stratum": "V1",
            "rule_id": "r",
            "source": "gitignore",
            "line_class": "folder",
            "label": "none",
        }
    ] * 10
    rows += [
        {
            "stratum": "V1",
            "rule_id": "r",
            "source": "gitignore",
            "line_class": "tool_artifact",
            "label": "real",
        }
    ] * 10
    [item] = tool.score_sheet(_write(tmp_path / "g.csv", rows))
    assert item["by_line_class"]["folder"]["precision"] == 0.0
    assert item["by_line_class"]["tool_artifact"]["precision"] == 1.0


def test_agreement_report_screens_each_stratum_and_checks_decoys(tool):
    manifest = []
    for i in range(12):
        manifest.append(
            {
                "item_id": f"v{i}",
                "stratum": "V2",
                "audit_group": "V",
                "substratum": "sole" if i < 8 else "corroborated",
                "population": "100",
            }
        )
    for i in range(12):
        manifest.append(
            {
                "item_id": f"h{i}",
                "stratum": "H1",
                "audit_group": "H",
                "substratum": "sole",
                "population": "300",
            }
        )
    for i in range(3):
        manifest.append(
            {
                "item_id": f"d{i}",
                "stratum": "D",
                "audit_group": "D",
                "substratum": "decoy",
                "population": "",
            }
        )
    ai = {row["item_id"]: "real" for row in manifest}
    human = dict(ai)
    human["v0"] = "none"  # one disagreement on a sole item that flips real -> not real
    human["h0"] = "none"
    human["h1"] = "none"  # two disagreements in H1
    for d in ("d0", "d1", "d2"):
        human[d] = "none"  # the AI named an agent on three decoys
    report = tool.agreement_report(ai, human, manifest)
    assert report["strata"]["V2"]["verdict"] == "humans label the stratum"  # sole flip
    assert report["strata"]["H1"]["verdict"] == "humans label the stratum"  # two disagreements
    assert report["decoys"]["ai_named_agent_human_none"] == 3
    assert report["decoys"]["verdict"] == "double the audit"
    assert set(report["groups"]) == {"V", "H", "D"}
    assert "weighted_percent_agreement" in report


# --- Held-back evidence: matches only the .gitignore parser finds (D-18) ------------


def test_held_back_gitignore_evidence_gets_its_own_stratum_and_never_corroborates(tool):
    held = _stored("o/a", "Claude Code", "claude.project", channel="file", source="gitignore")
    held["held_out"] = True
    tree = _stored("o/a", "Claude Code", "claude.project-tree", channel="file", source="tree")
    candidates = tool.build_candidates([held, tree], None, headline_names=None)
    by_rule = {row["rule_id"]: row for row in candidates}
    assert by_rule["claude.project"]["stratum"] == tool.HELD_OUT_STRATUM
    # Held-back evidence doesn't count, so it can't corroborate the committed file...
    assert by_rule["claude.project-tree"]["sole"] is True
    # ...and it is not single-source when the family has counted evidence.
    assert by_rule["claude.project"]["sole"] is False


def test_held_back_stratum_draws_a_small_sample(tool):
    rows = _candidates(50, 0, stratum=tool.HELD_OUT_STRATUM)
    for row in rows:
        row["source"] = "gitignore"
        row["line_class"] = "folder"
    main = [row for row in tool.allocate(rows, pulse="p", stack="rust") if not row["reserve"]]
    assert len(main) == tool.HELD_OUT_SIZE == 20


def test_held_back_stratum_is_scored_on_its_own_line(tool, tmp_path):
    sheet = tmp_path / "settled.csv"
    with sheet.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["stratum", "label", "rule_id", "source"])
        writer.writeheader()
        for index in range(20):
            writer.writerow(
                {
                    "stratum": tool.HELD_OUT_STRATUM,
                    "label": "real" if index < 18 else "none",
                    "rule_id": "cursor.baseline.file.cursor",
                    "source": "gitignore",
                }
            )
    [score] = tool.score_sheet(sheet)
    assert score["held_out"] is True
    assert score["gate"] == "held-out"  # decides whether the spelling counts, not a rule's class


def test_apply_leaves_rules_alone_for_held_back_strata(tool):
    catalogue = {"version": "a", "rules": [_rule("cursor.baseline.file.cursor", "corroborating")]}
    counted = _score("V1", ["cursor.baseline.file.cursor"], "gitignore", 0.5, "corroborating")
    held = {
        **_score(
            tool.HELD_OUT_STRATUM, ["cursor.baseline.file.cursor"], "gitignore", 0.9, "held-out"
        ),
        "held_out": True,
    }
    updated, report = tool.apply_scores(catalogue, [counted, held], "b")
    [rule] = updated["rules"]
    assert rule["provenance"]["validation"]["by_source"]["gitignore"]["stratum"] == "V1"
    assert any(tool.HELD_OUT_STRATUM in line for line in report)
