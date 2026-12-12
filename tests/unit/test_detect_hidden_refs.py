"""The opt-in `hidden_ref` channel against the frozen pack `2026-11-15`.

The collector lists each declared ref namespace with `git/matching-refs`,
fetches the commit only for refs whose rule also demands an author identity,
and reports every failed or malformed namespace as a partial result.
"""

from __future__ import annotations

from pathlib import Path

import httpx

from detect.channels import detect_hidden_refs
from detect.packs import load_pack_file
from discover.pipeline import Deps

ROOT = Path(__file__).resolve().parents[2]
PACK = load_pack_file(ROOT / "packs" / "2026-11-15.json")
REPO = "octo/one"


def _deps(handler) -> Deps:
    return Deps(
        client=httpx.Client(
            transport=httpx.MockTransport(handler), base_url="https://api.github.com"
        ),
        engine=None,
    )


def _ref(name: str, sha: str) -> dict:
    return {"ref": name, "object": {"sha": sha, "type": "commit"}}


def _herder_commit(email: str = "herder@localhost") -> dict:
    return {
        "author": {"name": "herder", "email": email, "date": "2026-11-01T00:00:00Z"},
        "committer": {"name": "herder", "email": email, "date": "2026-11-02T00:00:00Z"},
    }


def test_matching_refs_and_identity_rules_produce_hits_and_partial_status():
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requested.append(path)
        prefix = f"/repos/{REPO}/git/matching-refs/"
        if path == prefix + "dsh-superagent":
            return httpx.Response(200, json=[_ref("refs/dsh-superagent/run-1", "d1")])
        if path == prefix + "herder":
            return httpx.Response(
                200,
                json=[
                    _ref("refs/herder/session/checkpoint", "h1"),
                    "not-an-object",
                    {"ref": "refs/herder/no-object"},
                    _ref("refs/other/outside-namespace", "x1"),
                ],
            )
        if path == prefix + "hermes":
            return httpx.Response(409, json={"message": "Git Repository is empty."})
        if path == prefix + "notes":
            return httpx.Response(200, json={"message": "not a list"})
        if path == prefix + "openclaw":
            return httpx.Response(404, json={"message": "Not Found"})
        if path == f"/repos/{REPO}/git/commits/h1":
            return httpx.Response(200, json=_herder_commit())
        raise AssertionError(f"unexpected request {path}")

    result = detect_hidden_refs(_deps(handler), REPO, PACK)

    assert {hit.agent for hit in result.hits} >= {"DeepSeek Harness", "Herder"}
    assert result.status == "partial"
    assert result.stats["refs"] == 2  # malformed and out-of-namespace items skipped
    kinds = {(d.get("namespace"), d["kind"]) for d in result.stats["diagnostics"]}
    assert ("refs/hermes/", "fetch_failure") in kinds
    assert ("refs/notes/", "parse_failure") in kinds
    # Only the identity-scoped Herder ref needed its commit.
    assert [p for p in requested if "/git/commits/" in p] == [f"/repos/{REPO}/git/commits/h1"]


def test_identity_commit_failures_are_reported_per_ref():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/matching-refs/herder"):
            return httpx.Response(
                200,
                json=[_ref("refs/herder/a/one", "h1"), _ref("refs/herder/b/two", "h2")],
            )
        if path.endswith("/git/commits/h1"):
            return httpx.Response(422, json={"message": "No commit found"})
        if path.endswith("/git/commits/h2"):
            return httpx.Response(200, content=b"not json")
        return httpx.Response(200, json=[])

    result = detect_hidden_refs(_deps(handler), REPO, PACK)
    notes = {(d.get("ref"), d["kind"], d["note"]) for d in result.stats["diagnostics"]}
    assert ("refs/herder/a/one", "fetch_failure", "commit HTTP 422") in notes
    assert ("refs/herder/b/two", "parse_failure", "invalid commit JSON") in notes
    assert result.status == "partial"
    assert result.failure_kind is not None


def test_a_wrong_identity_does_not_satisfy_an_identity_scoped_rule():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/matching-refs/herder"):
            return httpx.Response(200, json=[_ref("refs/herder/a/one", "h1")])
        if path.endswith("/git/commits/h1"):
            return httpx.Response(200, json=_herder_commit(email="someone@example.com"))
        return httpx.Response(200, json=[])

    result = detect_hidden_refs(_deps(handler), REPO, PACK)
    assert result.status == "ok"
    identity_hits = [hit for hit in result.hits if hit.rule_id == "herder.checkpoint-identity"]
    assert identity_hits == []


def test_a_pack_without_hidden_ref_namespaces_skips_the_channel():
    v1 = load_pack_file(ROOT / "packs" / "2026-10-19.json")
    result = detect_hidden_refs(_deps(lambda request: httpx.Response(409)), REPO, v1)
    assert result.status == "skipped"
    assert result.hits == ()
