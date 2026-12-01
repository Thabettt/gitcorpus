"""Regression gate for a schema-v2 trace pack.

Static checks (no database):
  * every Agentic Much? baseline pattern in the mapping CSV resolves to rules or
    rejection-ledger entries that exist in the pack;
  * every rule id of the previous pack still exists (as a rule or a rejection);
  * every positive rule declares ``provenance.cohort`` and ``provenance.validation``.

Consistency checks (from ``2026-12-01``, see ``consistency_checks``):
  * every rule rolls up to its own family's rollup;
  * within a family, path rules that can match the same path share one lifecycle
    status, so one file never counts as both current and historical;
  * every rule of a ``retired`` family is ``retired``.

Replay (``--run``): re-evaluates the file and branch evidence stored for a past
detection run through the new pack and reports, per legacy agent, how many
repo-agent pairs the new pack still detects. No GitHub API calls are made.

Usage::

    PYTHONPATH=<checkout>/src python scripts/check_trace_pack.py \
        --pack packs/2026-11-15.json --previous packs/2026-11-14.json \
        --mapping packs/sources/2026-11-15/baseline-mapping.csv [--run 101]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# First pack held to ``consistency_checks``; earlier packs are frozen as built.
CONSISTENCY_FROM = "2026-12-01"


def static_checks(
    pack_doc: dict,
    previous_doc: dict | None = None,
    mapping_path: Path | None = None,
    *,
    require_provenance: bool = True,
) -> list[str]:
    """Problems that must block a pack release; an empty list means it may ship."""
    errors: list[str] = []
    ids = {r["id"] for r in pack_doc["rules"]} | {r["id"] for r in pack_doc["rejections"]}
    if mapping_path is not None:
        with mapping_path.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            if not row["outcome"]:
                errors.append(f"baseline {row['channel']}:{row['pattern']} has no outcome")
            for rule_id in row["rules"].split():
                if rule_id not in {"noise", "ledger"} and rule_id not in ids:
                    errors.append(f"baseline {row['pattern']!r} points at missing rule {rule_id}")
            if not row["rules"].strip():
                errors.append(f"baseline {row['pattern']!r} maps to nothing")
    if previous_doc is not None:
        for rule in previous_doc["rules"] + previous_doc["rejections"]:
            if rule["id"] not in ids:
                errors.append(f"previous rule {rule['id']} disappeared without a ledger entry")
    if require_provenance:
        for rule in pack_doc["rules"]:
            if rule.get("disposition") != "positive":
                continue
            provenance = rule.get("provenance") or {}
            if "cohort" not in provenance or "validation" not in provenance:
                errors.append(f"rule {rule['id']} lacks provenance.cohort/validation")
    return errors


def _path_matches(spec: dict, path: str) -> bool:
    if spec.get("root") and "/" in path:
        return False
    regex = spec.get("regex")
    if regex is None:
        return spec.get("equals") is not None and path == spec["equals"]
    flags = 0 if spec.get("case_sensitive", True) else re.IGNORECASE
    return re.search(regex, path, flags) is not None


def _top_level_alternatives(body: str) -> list[str]:
    depth, current, out = 0, "", []
    for char in body:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "|" and depth == 0:
            out.append(current)
            current = ""
        else:
            current += char
    out.append(current)
    return out


def sample_paths(spec: dict) -> set[str]:
    """Concrete paths a path rule matches, for overlap checks.

    Each top-level alternative becomes a literal (``.+``/``.*`` as ``x.md``,
    ``[^/]+`` as ``x``, an inner group as its first branch, lookaheads dropped),
    tried at the root, nested under ``pkg/`` and as a folder. Only paths the rule
    really matches are kept, so the expansion never invents a match.
    """
    regex = spec.get("regex")
    if regex is None:
        return {spec["equals"]} if spec.get("equals") else set()
    core = regex.replace("(?:^|/)", "").lstrip("^").rstrip("$")
    group = re.fullmatch(r"\(\?:(.*)\)", core)
    found: set[str] = set()
    for alternative in _top_level_alternatives(group.group(1) if group else core):
        literal = re.sub(r"\(\?![^)]*\)\)?", "", alternative)
        literal = literal.replace("\\.", ".").replace(".+", "x.md").replace(".*", "x.md")
        literal = literal.replace("[^/]+", "x")
        literal = re.sub(r"\(\?:([^|)]*)(?:\|[^)]*)?\)\??", r"\1", literal)
        literal = re.sub(r"[()?\[\]^$\\]", "", literal)
        stem = literal.rstrip("/")
        for candidate in (literal, f"pkg/{literal}", f"{stem}/x.md", f"pkg/{stem}/x.md"):
            if candidate and _path_matches(spec, candidate):
                found.add(candidate)
    return found


def consistency_checks(pack_doc: dict) -> list[str]:
    """Rule-to-rule agreement that a builder can silently break."""
    errors: list[str] = []
    families = {family["id"]: family for family in pack_doc["families"]}
    positive = [
        rule
        for rule in pack_doc["rules"]
        if rule.get("enabled", True) and rule.get("disposition") == "positive"
    ]
    for rule in positive:
        family = families[rule["family_id"]]
        expected = family.get("rollup_family") or family["id"]
        actual = (rule.get("lineage") or {}).get("rollup_family") or rule["family_id"]
        if actual != expected:
            errors.append(f"rule {rule['id']} rolls up to {actual}, its family to {expected}")
        status = rule["lifecycle"]["status"]
        if family.get("status") == "retired" and status != "retired":
            errors.append(f"rule {rule['id']} is {status} in retired family {family['id']}")
    by_family: dict[str, list[dict]] = defaultdict(list)
    for rule in positive:
        if "path" in rule.get("match", {}):
            by_family[rule["family_id"]].append(rule)
    reported: set[tuple[str, str]] = set()
    for rules in by_family.values():
        for rule in rules:
            for path in sorted(sample_paths(rule["match"]["path"])):
                for other in rules:
                    if other is rule or other["lifecycle"]["status"] == rule["lifecycle"]["status"]:
                        continue
                    pair = tuple(sorted((rule["id"], other["id"])))
                    if pair in reported or not _path_matches(other["match"]["path"], path):
                        continue
                    reported.add(pair)
                    errors.append(
                        f"{rule['id']} ({rule['lifecycle']['status']}) and {other['id']} "
                        f"({other['lifecycle']['status']}) both match {path}"
                    )
    return errors


def replay(pack_path: Path, run_id: int) -> None:
    import sqlalchemy as sa

    from detect import attribution
    from detect.packs import load_pack_file
    from enrich.trees_first import FilePresence

    pack = load_pack_file(pack_path)
    engine = sa.create_engine(os.environ["DATABASE_URL"])
    files: dict[int, set[str]] = defaultdict(set)
    branches: dict[int, set[str]] = defaultdict(set)
    legacy: dict[tuple[str, int], set[str]] = defaultdict(set)
    query = sa.text(
        "SELECT agent, channel, repo_id, evidence->>'path' AS path, evidence->>'head' AS head "
        "FROM detection_evidence WHERE run_id = :run AND agent <> 'Generic' "
        "AND channel IN ('file', 'branch', 'commit_trailer', 'author', 'label', 'issue')"
    )
    with engine.connect() as connection:
        for agent, channel, repo, path, head in connection.execute(query, {"run": run_id}):
            legacy[(agent, repo)].add(channel)
            if channel == "file" and path:
                files[repo].add(path)
            elif channel == "branch" and head:
                branches[repo].add(head)
    detected: dict[int, set[str]] = defaultdict(set)
    for repo, paths in files.items():
        presence = FilePresence("replay", frozenset(paths), False, "tree")
        for hit in attribution.match_files(pack, presence):
            if hit.is_positive and hit.family_name:
                detected[repo].add(hit.family_name)
    for repo, heads in branches.items():
        for hit in attribution.match_branches(pack, sorted(heads)):
            if hit.is_positive and hit.family_name:
                detected[repo].add(hit.family_name)
    family_of = _legacy_family_names(pack)
    total, kept, identity_only = Counter(), Counter(), Counter()
    for (agent, repo), channels in legacy.items():
        total[agent] += 1
        if family_of.get(agent, agent) in detected.get(repo, set()):
            kept[agent] += 1
        elif channels <= {"commit_trailer", "author", "issue", "label"}:
            identity_only[agent] += 1
    print(f"replay of run {run_id} through {pack.version} (file + branch evidence only)")
    print(f"{'legacy agent':24s} {'pairs':>7s} {'kept':>7s} {'identity-only':>14s}")
    for agent, count in total.most_common():
        print(f"{agent:24s} {count:7d} {kept[agent]:7d} {identity_only[agent]:14d}")
    print(
        f"{'TOTAL':24s} {sum(total.values()):7d} {sum(kept.values()):7d} "
        f"{sum(identity_only.values()):14d}"
    )


def _legacy_family_names(pack) -> dict[str, str]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from build_trace_pack_2026_11_15 import FAMILY_OF

    names = {family.id: family.name for family in pack.families}
    return {legacy: names.get(fid, legacy) for legacy, fid in FAMILY_OF.items()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--run", type=int)
    args = parser.parse_args()
    pack_doc = json.loads(args.pack.read_text(encoding="utf-8"))
    previous_doc = json.loads(args.previous.read_text(encoding="utf-8")) if args.previous else None
    errors = static_checks(pack_doc, previous_doc, args.mapping)
    if str(pack_doc.get("version", "")) >= CONSISTENCY_FROM:
        errors += consistency_checks(pack_doc)
    for error in errors:
        print(f"FAIL {error}")
    print(f"static checks: {'FAILED' if errors else 'passed'} ({len(errors)} problems)")
    if args.run is not None:
        replay(args.pack, args.run)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
