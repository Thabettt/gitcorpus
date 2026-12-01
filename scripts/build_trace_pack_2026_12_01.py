"""Build the source catalogue for trace pack 2026-12-01.

2026-12-01 is 2026-11-15 with corrections only: no rule is added, removed or
renamed. Every correction is listed explicitly below and checked against the
value it replaces, so the script stops if its input is not the 2026-11-15
catalogue it was written for. Background and measured effects:
docs/findings/2026-11-29-product-attribution-within-families.md.

1. Rollup: 17 rules for SpecKit, Serena, Taskmaster, Rulesync and ChatGPT carried
   ``lineage.rollup_family: "aider"`` (copied from an Aider template rule), so
   their evidence was filed under Aider. Each now rolls up to its own family, and
   the framework-family ones get ``layer: framework``.
2. Deprecated: ``.cursorrules`` and the OpenHands ``skills/`` and
   ``microagents/`` folders are still read by their products, with a newer form
   preferred (guide §13.2). Two rules disagreed on ``.cursorrules`` (legacy vs
   current); both are now ``deprecated``.
3. OpenHands paths: the broad ``.openhands/`` baseline rule no longer matches the
   ``skills/`` and ``microagents/`` folders, which the deprecated rule now matches
   at any depth, so each path has one status.
4. Compatibility twins: six baseline rules said ``current`` for paths that an
   existing rule records as ``compatibility``.
5. Retired families: baseline rules of the retired Brokk, GPT-Engineer and Sweep
   families said ``legacy``; they are ``retired`` like their families and
   siblings. Historical rules also declare no current presence in the pack
   itself instead of relying on the matcher's override.

Usage::

    python scripts/build_trace_pack_2026_12_01.py \
        --previous packs/sources/2026-11-15/catalogue.json \
        --mapping-in packs/sources/2026-11-15/baseline-mapping.csv \
        --out packs/sources/2026-12-01/catalogue.json \
        --mapping packs/sources/2026-12-01/baseline-mapping.csv
    python -m detect.packs build --src packs/sources/2026-12-01 \
        --version 2026-12-01 --out packs/2026-12-01.json
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
from pathlib import Path

VERSION = "2026-12-01"
CHECKED_AT = "2026-12-01"
PREVIOUS = "2026-11-15"
FINDINGS = "docs/findings/2026-11-29-product-attribution-within-families.md"

ROLLUP_FIXES = (
    "taskmaster.baseline.file.readme-task-master-md",
    "taskmaster.baseline.file.taskmaster-md",
    "taskmaster.baseline.file.taskmaster",
    "speckit.baseline.file.specify-memory-constitution-md",
    "speckit.baseline.file.specify",
    "serena.baseline.file.serena",
    "serena.baseline.branch.serena",
    "rulesync.baseline.file.rulesync",
)

CURSOR_DOCS = "https://docs.cursor.com/context/rules"
OPENHANDS_DOCS = "https://docs.openhands.dev/overview/skills"
DEPRECATED = {
    "cursor.legacy-rules": (
        CURSOR_DOCS,
        "Deprecated: Cursor still reads .cursorrules; Project Rules (.cursor/rules) are "
        "preferred. Rule id kept from 2026-11-14.",
    ),
    "cursor.baseline.file.cursorrules": (
        CURSOR_DOCS,
        "Deprecated: Cursor still reads .cursorrules; Project Rules (.cursor/rules) are "
        "preferred. Agentic Much? file heuristic, v1 semantics (any depth, substring).",
    ),
    "openhands.legacy-skills": (
        OPENHANDS_DOCS,
        "Deprecated: OpenHands still loads .openhands/skills and .openhands/microagents; "
        ".agents/skills is preferred. Rule id kept from 2026-11-14.",
    ),
}
OPENHANDS_SKILLS = r"(?:^|/)\.openhands/(?:skills|microagents)/.+$"
OPENHANDS_BROAD = r"(?:^|/)\.openhands/(?!(?:skills|microagents)/)"

COMPATIBILITY_TWINS = {
    "devin.baseline.file.windsurf": "devin.windsurf-compat",
    "devin.baseline.file.windsurfrules": "devin.windsurf-compat",
    "zoo-code.baseline.file.roo": "zoo.roo-compat",
    "zoo-code.baseline.file.roorules": "zoo.roo-compat",
    "kilo-code.baseline.file.kilocode": "kilo.compatibility",
    "kilo-code.baseline.file.kilocodeignore": "kilo.compatibility",
}


class InputMismatch(RuntimeError):
    """The input catalogue is not the one these corrections were written for."""


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise InputMismatch(message)


def build(previous: dict) -> tuple[dict, list[dict]]:
    doc = copy.deepcopy(previous)
    _expect(doc.get("version") == PREVIOUS, f"expected catalogue {PREVIOUS}")
    doc["version"] = VERSION
    families = {family["id"]: family for family in doc["families"]}
    rules = {rule["id"]: rule for rule in doc["rules"]}
    log: list[dict] = []

    def record(rule_id: str, change: str) -> None:
        log.append({"rule": rule_id, "change": change})

    # 1. Rollup (and layer for framework families).
    wrong = [
        rule
        for rule in doc["rules"]
        if (rule.get("lineage") or {}).get("rollup_family") not in (None, rule["family_id"])
    ]
    _expect(len(wrong) == 17, f"expected 17 wrong rollups, found {len(wrong)}")
    for rule in wrong:
        _expect(rule["lineage"]["rollup_family"] == "aider", f"{rule['id']}: rollup not aider")
        rule["lineage"]["rollup_family"] = rule["family_id"]
        record(rule["id"], f"rollup_family aider -> {rule['family_id']}")
        if families[rule["family_id"]]["kind"] == "framework":
            _expect(rule["semantics"]["layer"] == "executor", f"{rule['id']}: layer")
            rule["semantics"]["layer"] = "framework"
            record(rule["id"], "layer executor -> framework")
    _expect(
        {r["id"] for r in wrong if families[r["family_id"]]["kind"] == "framework"}
        == set(ROLLUP_FIXES),
        "framework rules with a wrong rollup differ from the reviewed list",
    )

    # 2. Deprecated.
    for rule_id, (source, note) in DEPRECATED.items():
        rule = rules[rule_id]
        old = rule["lifecycle"]["status"]
        _expect(old in {"legacy", "current"}, f"{rule_id}: unexpected status {old}")
        rule["lifecycle"]["status"] = "deprecated"
        rule["lifecycle"]["uncertainty"] = (
            f"Source-checked as deprecated on {CHECKED_AT} ({source}): the product still "
            "reads this fingerprint and prefers a newer form. Introduction and end dates "
            "are not established."
        )
        semantics = rule["semantics"]
        semantics["evidence"] = "configuration"
        semantics["counts_as_repository_presence"] = True
        semantics["counts_as_current_presence"] = True
        semantics["counts_as_historical_attribution"] = False
        rule["note"] = note
        if rule["provenance"].get("cohort") == "2026-11-14":
            rule["provenance"]["source_url"] = source
            rule["provenance"]["checked_at"] = CHECKED_AT
        record(rule_id, f"lifecycle {old} -> deprecated; meaning configuration")

    # 3. OpenHands paths: one status per path.
    skills = rules["openhands.legacy-skills"]["match"]["path"]
    _expect(skills["regex"] == r"^\.openhands/(?:skills|microagents)/.+$", "openhands skills")
    skills.update(regex=OPENHANDS_SKILLS, root=False)
    record("openhands.legacy-skills", "match widened to any depth")
    broad = rules["openhands.baseline.file.openhands"]["match"]["path"]
    _expect(broad["regex"] == r"(?:^|/)\.openhands/", "openhands broad rule")
    broad["regex"] = OPENHANDS_BROAD
    rules["openhands.baseline.file.openhands"]["note"] = (
        "Agentic Much? file heuristic, v1 semantics (any depth, substring). Since 2026-12-01 "
        "the skills/ and microagents/ folders belong to openhands.legacy-skills."
    )
    record("openhands.baseline.file.openhands", "match excludes skills/ and microagents/")

    # 4. Compatibility twins.
    for rule_id, twin in COMPATIBILITY_TWINS.items():
        rule = rules[rule_id]
        _expect(rule["lifecycle"]["status"] == "current", f"{rule_id}: not current")
        _expect(rules[twin]["lifecycle"]["status"] == "compatibility", f"{twin}: not compat")
        rule["lifecycle"]["status"] = "compatibility"
        rule["lifecycle"]["uncertainty"] = (
            f"Aligned in {VERSION} with {twin}, which records the same paths as "
            "compatibility. Dates not established."
        )
        record(rule_id, f"lifecycle current -> compatibility (as {twin})")

    # 5. Retired families, and historical rules that say so in the pack.
    retired = []
    for rule in doc["rules"]:
        family = families[rule["family_id"]]
        if family.get("status") == "retired" and rule["lifecycle"]["status"] == "legacy":
            rule["lifecycle"]["status"] = "retired"
            rule["lifecycle"]["uncertainty"] = (
                f"Aligned in {VERSION} with the family's status (retired). Dates not established."
            )
            retired.append(rule["id"])
            record(rule["id"], "lifecycle legacy -> retired (family retired)")
    _expect(len(retired) == 13, f"expected 13 retired-family rules, found {len(retired)}")
    for rule in doc["rules"]:
        if rule["lifecycle"]["status"] not in {"legacy", "retired"}:
            continue
        semantics = rule["semantics"]
        if semantics["counts_as_current_presence"] or semantics["counts_in_current_ratio"]:
            semantics["counts_as_current_presence"] = False
            semantics["counts_in_current_ratio"] = False
            record(rule["id"], "current presence and current ratio off (historical)")
        if rule["channel"] in {"file", "workflow"} and semantics["evidence"] == "configuration":
            semantics["evidence"] = "historical_lineage"
            record(rule["id"], "meaning configuration -> historical_lineage")

    catalogue = doc["catalogue"]
    catalogue["built_from"] = {
        "previous": f"packs/sources/{PREVIOUS}/catalogue.json",
        "generator": "scripts/build_trace_pack_2026_12_01.py",
        "findings": FINDINGS,
        "baseline": catalogue["built_from"].get("baseline"),
    }
    catalogue["corrections"] = log
    return doc, log


def mapping(rows: list[dict]) -> list[dict]:
    out = [dict(row) for row in rows]
    hits = [row for row in out if row["channel"] == "files" and row["pattern"] == ".openhands/"]
    _expect(len(hits) == 1, "baseline mapping row for .openhands/ not found")
    rules = hits[0]["rules"].split()
    if "openhands.legacy-skills" not in rules:
        rules.append("openhands.legacy-skills")
    hits[0]["rules"] = " ".join(rules)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--mapping-in", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mapping", type=Path, required=True)
    args = parser.parse_args()
    previous = json.loads(args.previous.read_text(encoding="utf-8"))
    catalogue, log = build(previous)
    with args.mapping_in.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(catalogue, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    with args.mapping.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["channel", "pattern", "subtype", "outcome", "rules"]
        )
        writer.writeheader()
        writer.writerows(mapping(rows))
    changed = {entry["rule"] for entry in log}
    print(
        f"{VERSION}: {len(catalogue['rules'])} rules, {len(changed)} corrected, {len(log)} changes"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
