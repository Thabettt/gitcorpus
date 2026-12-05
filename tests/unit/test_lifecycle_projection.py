"""The schema-v2 family cards built from one repo's hits.

`_lifecycle_projection` turns rule-backed hits into per-family lifecycle flags
(ever observed, currently configured, historical activity, ...). Every
lifecycle panel of a v2 detection is built from these flags.
"""

from __future__ import annotations

from detect.attribution import Hit
from detect.orchestrator import _lifecycle_projection, _RepoScan


def _scan(*hits: Hit) -> _RepoScan:
    return _RepoScan(
        repo_id=1,
        full_name="octo/one",
        stargazers=1,
        hits=list(hits),
        results={},
        pr_result=None,
        history_stats={},
    )


def _hit(**overrides) -> Hit:
    fields = {
        "agent": "Claude Code",
        "channel": "file",
        "evidence": {"path": "CLAUDE.md"},
        "family_id": "claude",
        "family_name": "Claude",
        "observed_as": "Claude Code",
        "rule_id": "claude.file.claude-md",
        "evidence_semantics": "configuration",
        "is_current": True,
        "is_historical": False,
        "metric_eligibility": {"repository_presence": True, "current_presence": True},
    }
    fields.update(overrides)
    return Hit(**fields)


def test_hits_without_rule_ids_produce_no_lifecycle_projection():
    # Schema-v1 packs emit hits without rule ids; they get no family cards.
    assert _lifecycle_projection(_scan(_hit(rule_id=None))) == {}


def test_current_configuration_file_is_present_configured_and_observed():
    projection = _lifecycle_projection(_scan(_hit()))
    assert projection["current_families"] == ["Claude"]
    assert projection["currently_configured"] == ["Claude"]
    assert projection["ever_observed"] == ["Claude"]
    # Configuration is not activity, current or historical.
    assert projection["current_activity"] == []
    assert projection["historical_activity"] == []
    [family] = projection["families"]
    assert family["family_id"] == "claude"
    assert family["channels"] == ["file"]
    assert family["semantics"] == ["configuration"]
    assert family["rule_ids"] == ["claude.file.claude-md"]
    assert family["authored_commits"] == 0


def test_historical_authorship_counts_distinct_commits_once():
    def commit(sha: str) -> Hit:
        return _hit(
            channel="commit_trailer",
            evidence={"commit": sha},
            rule_id="claude.trailer.co-author",
            evidence_semantics="authorship",
            is_current=False,
            is_historical=True,
            metric_eligibility={"authorship": True, "historical_attribution": True},
        )

    projection = _lifecycle_projection(_scan(commit("a1"), commit("a1"), commit("b2")))
    assert projection["historical_activity"] == ["Claude"]
    assert projection["ever_observed"] == ["Claude"]  # historical evidence counts
    assert projection["current_families"] == []
    assert projection["families"][0]["authored_commits"] == 2
    assert projection["authored_commits"] == 2


def test_current_activity_excludes_configuration_and_orchestration():
    activity = _hit(
        channel="pr_metadata",
        evidence={"pr": 7},
        rule_id="codex.pr.branch",
        family_id="codex",
        family_name="Codex",
        observed_as="Codex",
        agent="Codex",
        evidence_semantics="activity",
        metric_eligibility={"activity": True},
    )
    orchestration = _hit(
        channel="bot",
        rule_id="claude.bot.orchestrator",
        evidence_semantics="orchestration",
        metric_eligibility={"activity": True},
    )
    projection = _lifecycle_projection(_scan(activity, orchestration))
    assert projection["current_activity"] == ["Codex"]
    # Orchestration without authorship eligibility is flagged separately.
    assert projection["orchestration_only"] == ["Claude"]


def test_rejected_hits_are_listed_as_noise_and_never_become_families():
    rejected = _hit(
        is_positive=False,
        rule_id="reject.human-named-claude",
        channel="author",
        observed_as="claude",
        explanatory_note="A human contributor named Claude",
    )
    projection = _lifecycle_projection(_scan(rejected))
    assert projection["families"] == []
    assert projection["rejected_noise"] == [
        {
            "rule_id": "reject.human-named-claude",
            "observed_as": "claude",
            "channel": "author",
            "note": "A human contributor named Claude",
        }
    ]


def test_special_semantics_and_notes_set_their_own_flags():
    projection = _lifecycle_projection(
        _scan(
            _hit(
                rule_id="cursor.review",
                family_id="cursor",
                family_name="Cursor",
                agent="Cursor",
                evidence_semantics="review_participation",
                metric_eligibility={},
            ),
            _hit(
                rule_id="aider.legacy",
                family_id="aider",
                family_name="Aider",
                agent="Aider",
                evidence_semantics="configuration",
                metric_eligibility={"repository_presence": True},
                explanatory_note="Legacy marker present; current use unknown",
            ),
            _hit(
                rule_id="cline.checkpoint",
                family_id="cline",
                family_name="Cline",
                agent="Cline",
                evidence_semantics="recovery_checkpoint",
                metric_eligibility={},
            ),
            _hit(
                rule_id="openhands.lineage",
                family_id="openhands",
                family_name="OpenHands",
                agent="OpenHands",
                evidence_semantics="ambiguous_lineage",
                metric_eligibility={},
                variant="OpenDevin",
            ),
        )
    )
    assert projection["review_participation"] == ["Cursor"]
    assert projection["legacy_markers"] == ["Aider"]
    assert projection["recovery_checkpoint"] == ["Cline"]
    assert projection["ambiguous_lineage"] == ["OpenHands"]
    # A legacy marker without current-presence eligibility is observed, not present.
    assert projection["ever_observed"] == ["Aider"]
    assert projection["current_families"] == []
    families = {family["family_id"]: family for family in projection["families"]}
    assert families["aider"]["notes"] == ["Legacy marker present; current use unknown"]
    assert families["openhands"]["variants"] == ["OpenDevin"]


def test_missing_family_metadata_falls_back_to_unknown_and_agent_name():
    projection = _lifecycle_projection(
        _scan(_hit(family_id=None, family_name=None, observed_as=None, agent="Kiro"))
    )
    [family] = projection["families"]
    assert family["family_id"] == "unknown"
    assert family["family_name"] == "Kiro"
    assert family["observed_as"] == ["Kiro"]
    # Missing semantics default to activity.
    unknown = _lifecycle_projection(_scan(_hit(evidence_semantics=None)))
    assert unknown["families"][0]["semantics"] == ["activity"]


# --- Narrow headline (decision ledger 14.9; known defects D-16, D-17) -------------


def _review(**overrides) -> Hit:
    fields = {
        "agent": "CodeRabbit",
        "channel": "pr_metadata",
        "evidence": {"pr": 7},
        "family_id": "coderabbit",
        "family_name": "CodeRabbit",
        "observed_as": "CodeRabbit",
        "rule_id": "coderabbit.review-app.pr-reviewer",
        "evidence_semantics": "review_participation",
        "metric_eligibility": {"repository_presence": True, "current_presence": True},
    }
    fields.update(overrides)
    return _hit(**fields)


def test_review_only_family_is_not_a_headline_family():
    projection = _lifecycle_projection(_scan(_review()))
    assert projection["current_families"] == []
    assert projection["review_only_families"] == ["CodeRabbit"]
    assert projection["review_participation"] == ["CodeRabbit"]


def test_review_does_not_hide_a_family_that_also_writes_code():
    commit = _hit(
        agent="Codex",
        channel="commit_trailer",
        evidence={"commit": "c1"},
        family_id="codex",
        family_name="Codex",
        rule_id="codex.trailer",
        evidence_semantics="authorship",
        metric_eligibility={"current_presence": True, "authorship": True},
    )
    review = _review(agent="Codex", family_id="codex", family_name="Codex", rule_id="codex.review")
    projection = _lifecycle_projection(_scan(review, commit))
    assert projection["current_families"] == ["Codex"]
    assert projection["review_only_families"] == []


def test_non_coding_agent_categories_stay_out_of_the_headline():
    serena = _hit(agent="Serena", family_id="serena", family_name="Serena", rule_id="serena.dir")
    claude = _hit()
    projection = _lifecycle_projection(
        _scan(serena, claude), headline_families=frozenset({"claude"})
    )
    assert projection["current_families"] == ["Claude"]
    assert projection["other_current_families"] == ["Serena"]


def test_legacy_configuration_after_current_activity_is_not_currently_configured():
    activity = _hit(
        channel="branch",
        evidence={"branch": "claude/x"},
        rule_id="claude.branch",
        evidence_semantics="activity",
        metric_eligibility={"current_presence": True, "activity": True},
    )
    legacy_file = _hit(
        rule_id="claude.legacy-file",
        is_current=False,
        is_historical=True,
        metric_eligibility={"repository_presence": True},
    )
    projection = _lifecycle_projection(_scan(activity, legacy_file))
    assert projection["current_families"] == ["Claude"]
    assert projection["currently_configured"] == []


# --- Two-bound headline: evidence of use (decision ledger 14.9) -----------------


def _commit(**overrides) -> Hit:
    fields = {
        "channel": "commit_trailer",
        "evidence": {"commit": "c1"},
        "rule_id": "claude.co-author",
        "evidence_semantics": "authorship",
        "metric_eligibility": {"current_presence": True, "authorship": True},
    }
    fields.update(overrides)
    return _hit(**fields)


def test_configuration_alone_counts_in_the_headline_but_not_as_use():
    projection = _lifecycle_projection(_scan(_hit()))
    assert projection["current_families"] == ["Claude"]
    assert projection["use_evidence_families"] == []
    assert projection["families"][0]["use_presence"] is False


def test_authorship_activity_and_generated_code_are_evidence_of_use():
    for semantics in ("authorship", "activity", "generated_code"):
        projection = _lifecycle_projection(_scan(_hit(), _commit(evidence_semantics=semantics)))
        assert projection["use_evidence_families"] == ["Claude"], semantics
        assert projection["families"][0]["use_presence"] is True


def test_review_is_not_evidence_of_use():
    codex_file = _hit(agent="Codex", family_id="codex", family_name="Codex", rule_id="codex.agents")
    review = _review(agent="Codex", family_id="codex", family_name="Codex", rule_id="codex.review")
    projection = _lifecycle_projection(_scan(codex_file, review))
    assert projection["current_families"] == ["Codex"]
    assert projection["use_evidence_families"] == []


def test_orchestration_is_not_evidence_of_use():
    orca = _hit(evidence_semantics="orchestration", rule_id="claude.orchestrator")
    projection = _lifecycle_projection(_scan(orca))
    assert projection["current_families"] == ["Claude"]
    assert projection["use_evidence_families"] == []


def test_legacy_rule_authorship_is_not_current_use():
    legacy = _commit(is_current=False, is_historical=True, metric_eligibility={"authorship": True})
    projection = _lifecycle_projection(_scan(_hit(), legacy))
    assert projection["current_families"] == ["Claude"]
    assert projection["use_evidence_families"] == []


def test_use_by_a_non_coding_agent_family_stays_out_of_the_lower_bound():
    serena = _commit(agent="Serena", family_id="serena", family_name="Serena", rule_id="serena.x")
    projection = _lifecycle_projection(
        _scan(serena, _hit()), headline_families=frozenset({"claude"})
    )
    assert projection["current_families"] == ["Claude"]
    assert projection["use_evidence_families"] == []
