"""Precision labelling for a detection run: draw, rater sheets, score, agree, apply.

Design: the labelling protocol of 2026-12-05 (dissecting-literature analysis),
which keeps the round trip of docs/findings/2026-11-15-trace-pack-audit.md §5
(Wilson gate, 60-row strata, write-back into a *new* pack version) and fixes the
defects recorded in engineering/15-known-defects.md (L-1 to L-6):

* population: evidence the headline counts -- current presence, coding-agent
  families, no review participation, no ``Generic`` marker (L-4);
* strata: named groups from a frozen JSON file (``--groups``), or one stratum per
  (family, channel/source) by default; every stratum split into **sole** hits
  (no other counted evidence for that family in the repo, 40) and **corroborated**
  hits (20); ``.gitignore`` strata allocated by line type;
* caps: one item per repo per stratum, two per repo per stack, three repos per
  owner per stratum; a 20% reserve drawn in order replaces ``gone`` items;
* seed: derived from a public randomness-beacon pulse published *after* the
  protocol is frozen, so nobody can try seeds (L-6);
* rater sheets withhold the detector's call and are shuffled per rater (L-5/L-6);
* ``score`` reports ``unsure`` excluded and counted as false (L-3), per
  sub-stratum and weighted by population;
* ``agree`` compares the AI labeller with the human audit (kappa, Gwet's AC1,
  direction of disagreement), dropping ``gone`` items;
* ``apply`` keys precision by (rule, evidence source) and refuses a rule scored
  twice for one source (L-1); pooled strata are written as ``pooled``, never as a
  rule's own measured precision (L-2);
* held-back evidence -- ``.gitignore`` matches only the parser finds, stored with
  ``normalized_only`` and kept out of the headline (D-18) -- gets its own small
  stratum (``gitignore-held-out``, 20 items). It never corroborates, is scored on
  its own line, and ``apply`` leaves rules alone for it: its result decides whether
  those spellings start counting, not a rule's confidence class.

n = 60 per stratum is the smallest round size that can clear the 0.90 Wilson
lower bound with one false positive (59/60 -> 0.911); 30/30 reaches only 0.886.

Usage::

    PYTHONPATH=src python scripts/trace_pack_validation_sample.py draw \
        --run 166 --stack rust --pulse <beacon-pulse-hex> [--groups groups.json] \
        --out packs/validation/<version>/rust-manifest.csv
    python scripts/trace_pack_validation_sample.py rater-sheet \
        --manifest rust-manifest.csv --rater human-1 --pulse <pulse> --out human-1.csv
    python scripts/trace_pack_validation_sample.py audit --manifest rust-manifest.csv
        --groups g.json --decoys rust-decoys.csv --pulse <pulse> --stack rust --out audit.csv
    python scripts/trace_pack_validation_sample.py score --sheet settled.csv [--out s.json]
    python scripts/trace_pack_validation_sample.py agree --ai ai.csv --human human-1.csv
    python scripts/trace_pack_validation_sample.py apply --catalogue c.json \
        --scores s.json --version <NEW> --out new.json
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import random
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote, urlsplit

N_SOLE = 40
N_CORROBORATED = 20
RESERVE_SHARE = 0.20
MIN_PER_LINE_CLASS = 5
CAP_PER_REPO_PER_STACK = 2
CAP_REPOS_PER_OWNER = 3
STRONG_LOWER_BOUND = 0.90
HELD_OUT_STRATUM = "gitignore-held-out"
HELD_OUT_SIZE = 20
LABELS = ("real", "other", "none", "unsure")
_LEGACY_LABELS = {"tp": "real", "fp": "none", "404": "gone"}
RATER_COLUMNS = [
    "item_id",
    "repo",
    "where",
    "rater_id",
    "label",
    "family_named",
    "file_usage",
    "origin",
    "evidence_url",
    "evidence_quote",
    "rule_unclear",
    "note",
    "started_at",
    "finished_at",
]
KEY_COLUMNS = ["sheet", "opaque_id", "item_id", "repo"]
MANIFEST_COLUMNS = [
    "item_id",
    "stack",
    "stratum",
    "substratum",
    "line_class",
    "population",
    "reserve",
    "draw_order",
    "family",
    "channel",
    "source",
    "rule_id",
    "repo",
    "where",
    "evidence",
    "run_id",
    "pack_version",
]


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def stratum_seed(pulse: str, stack: str, stratum: str) -> int:
    """A per-stratum seed from the public beacon pulse (L-6)."""
    digest = hashlib.sha256(f"{pulse}|{stack}|{stratum}".encode()).hexdigest()
    return int(digest[:16], 16)


# --- where the rater looks (L-5) ----------------------------------------------------


def location(repo: str, channel: str, evidence: dict, scan_date: str) -> str:
    base = f"https://github.com/{repo}"
    until = f"?until={scan_date}" if scan_date else ""
    if evidence.get("pr") is not None:
        # Branch rows come from PRs; propagated rows are judged on their source PR.
        return f"{base}/pull/{evidence['pr']}"
    if channel == "issue" and evidence.get("number") is not None:
        return f"{base}/issues/{evidence['number']}"
    if evidence.get("commit"):
        return f"{base}/commit/{evidence['commit']}"
    if channel == "file":
        if evidence.get("source") == "gitignore":
            return f"{base}/commits/HEAD/.gitignore{until}"
        path = evidence.get("path") or (evidence.get("paths") or [""])[0]
        if path:
            return f"{base}/commits/HEAD/{quote(str(path), safe='/')}{until}"
    return base


# --- allocation -----------------------------------------------------------------


def _owner(repo: str) -> str:
    return repo.split("/", 1)[0].lower()


def _split_by_class(target: int, pools: dict[str, list[dict]]) -> dict[str, int]:
    """Proportional allocation with a floor of MIN_PER_LINE_CLASS per class."""
    total = sum(len(rows) for rows in pools.values())
    if total == 0 or target == 0:
        return {cls: 0 for cls in pools}
    shares = {cls: len(rows) / total for cls, rows in pools.items()}
    quota = {
        cls: min(len(pools[cls]), max(MIN_PER_LINE_CLASS, math.floor(target * share)))
        for cls, share in shares.items()
    }
    while sum(quota.values()) > target:
        largest = max(quota, key=lambda cls: quota[cls])
        quota[largest] -= 1
    order = sorted(pools, key=lambda cls: -shares[cls])
    while sum(quota.values()) < target:
        grown = False
        for cls in order:
            if quota[cls] < len(pools[cls]) and sum(quota.values()) < target:
                quota[cls] += 1
                grown = True
        if not grown:
            break
    return quota


def _evidence_key(row: dict) -> tuple[str, str]:
    return row["repo"], json.dumps(row["evidence"], sort_keys=True)


def allocate(
    candidates: list[dict],
    *,
    pulse: str,
    stack: str,
    scan_date: str = "",
    stratum_sizes: dict[str, int] | None = None,
) -> list[dict]:
    """Draw main items and a reserve per stratum and sub-stratum (protocol §4-§6).

    Each stratum takes 60 items (40 single-source, 20 corroborated) unless
    ``stratum_sizes`` sets a smaller total, as for audit-only clear-cut strata.
    Reserve items count toward the per-repo and per-owner caps, so that using a
    reserve item can never break a cap.
    """

    by_stratum: dict[str, list[dict]] = defaultdict(list)
    for row in candidates:
        by_stratum[row["stratum"]].append(row)
    per_repo_stack: Counter[str] = Counter()
    drawn: list[dict] = []
    for stratum in sorted(by_stratum):
        rng = random.Random(stratum_seed(pulse, stack, stratum))
        # One row per repo per stratum, picked at random (protocol §3.1).
        by_repo: dict[str, list[dict]] = defaultdict(list)
        for row in sorted(by_stratum[stratum], key=_evidence_key):
            by_repo[row["repo"]].append(row)
        one_per_repo = [rng.choice(rows) for _repo, rows in sorted(by_repo.items())]
        sole = [row for row in one_per_repo if row["sole"]]
        corroborated = [row for row in one_per_repo if not row["sole"]]
        default = HELD_OUT_SIZE if stratum == HELD_OUT_STRATUM else N_SOLE + N_CORROBORATED
        total = (stratum_sizes or {}).get(stratum, default)
        sole_target = round(total * N_SOLE / (N_SOLE + N_CORROBORATED))
        n_sole = min(sole_target, len(sole))
        n_corr = min(total - n_sole, len(corroborated))
        if n_corr < total - sole_target:
            n_sole = min(len(sole), total - n_corr)
        owners: Counter[str] = Counter()
        for name, pool, target in (("sole", sole, n_sole), ("corroborated", corroborated, n_corr)):
            if any(row.get("source") == "gitignore" for row in pool):
                pools: dict[str, list[dict]] = defaultdict(list)
                for row in pool:
                    pools[row.get("line_class") or "unclassified"].append(row)
                quotas = _split_by_class(target, pools)
            else:
                pools = {"": pool}
                quotas = {"": target}
            for line_class in sorted(pools):
                rows = sorted(pools[line_class], key=lambda r: r["repo"])
                seed = stratum_seed(pulse, stack, f"{stratum}|{name}|{line_class}")
                random.Random(seed).shuffle(rows)
                quota = quotas[line_class]
                reserve_quota = math.ceil(quota * RESERVE_SHARE)
                taken = 0
                for row in rows:
                    if taken >= quota + reserve_quota:
                        break
                    if owners[_owner(row["repo"])] >= CAP_REPOS_PER_OWNER:
                        continue
                    if per_repo_stack[row["repo"]] >= CAP_PER_REPO_PER_STACK:
                        continue
                    owners[_owner(row["repo"])] += 1
                    per_repo_stack[row["repo"]] += 1
                    suffix = f":{line_class}" if line_class else ""
                    drawn.append(
                        {
                            **row,
                            "item_id": f"{stack}:{stratum}:{name}{suffix}:{taken + 1:03d}",
                            "stack": stack,
                            "substratum": name,
                            "population": len(pool),
                            "reserve": taken >= quota,
                            "draw_order": taken + 1,
                            "where": row.get("where")
                            or location(row["repo"], row["channel"], row["evidence"], scan_date),
                        }
                    )
                    taken += 1
    return drawn


def _truthy(value: object) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes"}


def rater_sheet(
    manifest: list[dict], *, rater_id: str, pulse: str, prefix: str = "R"
) -> tuple[list[dict], list[dict]]:
    """A blind, shuffled sheet of the main items for one rater, and its key (L-5, L-8).

    Only an opaque id, the repo and where-to-look travel. Stratum, rule, family and
    population stay in the manifest, and the manifest's own item ids, which name the
    stratum and the decoys, stay in the key. So the sheet never shows the detector's
    call or which items are decoys.
    """
    items = [row for row in manifest if not _truthy(row.get("reserve"))]
    items = sorted(items, key=lambda row: str(row["item_id"]))
    random.Random(stratum_seed(pulse, rater_id, "rater-sheet")).shuffle(items)
    sheet: list[dict] = []
    key: list[dict] = []
    for number, row in enumerate(items, start=1):
        opaque = f"{prefix}{number:03d}"
        shown = {"item_id": opaque, "rater_id": rater_id, "repo": row.get("repo", "")}
        shown["where"] = row.get("where", "")
        sheet.append({column: shown.get(column, "") for column in RATER_COLUMNS})
        key.append(
            {"sheet": rater_id, "opaque_id": opaque, "item_id": row["item_id"], "repo": row["repo"]}
        )
    return sheet, key


def unblind(rows: list[dict], key: list[dict]) -> list[dict]:
    """A rater's rows with the manifest item ids put back from the key (L-8).

    Opaque ids repeat across raters, so the lookup is by (rater, opaque id). An id
    the key doesn't hold raises ``KeyError`` rather than being dropped.
    """
    lookup = {(row["sheet"], row["opaque_id"]): row["item_id"] for row in key}
    return [{**row, "item_id": lookup[(row["rater_id"], row["item_id"])]} for row in rows]


def _link_shape(url: str) -> str:
    parts = urlsplit(str(url)).path.strip("/").split("/")
    return parts[2] if len(parts) > 2 else "repo"


def decoy_link_shapes(audit: list[dict]) -> list[str]:
    """Link shapes only decoys have, by which a rater could pick them out (L-8)."""
    items = {_link_shape(row["where"]) for row in audit if row.get("audit_group") != "D"}
    decoys = {_link_shape(row["where"]) for row in audit if row.get("audit_group") == "D"}
    return sorted(decoys - items)


# --- scoring (L-3) ----------------------------------------------------------------


def normalize_label(raw: object) -> str:
    label = str(raw or "").strip().lower()
    return _LEGACY_LABELS.get(label, label)


def _row_label(row: dict) -> str:
    return normalize_label(row.get("adjudicated") or row.get("label"))


def _cell(counts: Counter) -> dict:
    n = counts["real"] + counts["other"] + counts["none"]
    low, high = wilson(counts["real"], n)
    conservative = n + counts["unsure"]
    return {
        "n": n,
        "tp": counts["real"],
        "precision": round(counts["real"] / n, 4) if n else None,
        "ci95": [round(low, 4), round(high, 4)],
        "n_conservative": conservative,
        "precision_conservative": round(counts["real"] / conservative, 4) if conservative else None,
        "unsure": counts["unsure"],
        "gone": counts["gone"],
    }


def score_sheet(path: Path) -> list[dict]:
    """Per-stratum precision with Wilson intervals from a settled sheet."""
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    cells: dict[str, Counter] = defaultdict(Counter)
    subcells: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    populations: dict[str, dict[str, int]] = defaultdict(dict)
    line_cells: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    rule_ids: dict[str, set[str]] = defaultdict(set)
    sources: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        stratum = row["stratum"]
        label = _row_label(row)
        if label not in (*LABELS, "gone"):
            continue
        cells[stratum][label] += 1
        if row.get("line_class"):
            line_cells[stratum][row["line_class"]][label] += 1
        if row.get("substratum"):
            subcells[stratum][row["substratum"]][label] += 1
            if row.get("population"):
                populations[stratum][row["substratum"]] = int(float(row["population"]))
        if row.get("rule_id"):
            rule_ids[stratum].add(row["rule_id"])
        if row.get("source"):
            sources[stratum].add(row["source"])
    scores = []
    for stratum, counts in sorted(cells.items()):
        item = {"stratum": stratum, **_cell(counts)}
        gate_low = item["ci95"][0]
        if subcells.get(stratum):
            by_sub = {name: _cell(sub) for name, sub in sorted(subcells[stratum].items())}
            item["by_substratum"] = by_sub
            pops = populations.get(stratum, {})
            total = sum(pops.get(name, 0) for name, cell in by_sub.items() if cell["n"])
            if total:
                item["weighted_precision"] = round(
                    sum(
                        pops.get(name, 0) / total * cell["precision"]
                        for name, cell in by_sub.items()
                        if cell["n"]
                    ),
                    4,
                )
            if "sole" in by_sub and by_sub["sole"]["n"]:
                gate_low = by_sub["sole"]["ci95"][0]  # sole hits decide (protocol §9.1)
        if line_cells.get(stratum):
            # Per .gitignore line type (protocol §4.2): these figures decide how each
            # type is treated in the next pack.
            item["by_line_class"] = {
                name: _cell(sub) for name, sub in sorted(line_cells[stratum].items())
            }
        item["gate"] = "strong" if gate_low >= STRONG_LOWER_BOUND else "corroborating"
        if stratum == HELD_OUT_STRATUM:
            # Decides whether parser-only spellings start counting, not a rule's class.
            item["held_out"] = True
            item["gate"] = "held-out"
        item["rule_ids"] = sorted(rule_ids[stratum])
        item["source"] = ",".join(sorted(sources[stratum]))
        item["sheet"] = path.name
        scores.append(item)
    return scores


# --- agreement between the AI labeller and the human audit ------------------------


def agreement(ai: dict[str, str], human: dict[str, str]) -> dict:
    """Agreement on shared items; ``gone`` is timing, not judgement, so it is dropped."""
    pairs = []
    dropped = 0
    for item in sorted(set(ai) & set(human)):
        a, h = normalize_label(ai[item]), normalize_label(human[item])
        if "gone" in (a, h):
            dropped += 1
            continue
        pairs.append((a, h))
    n = len(pairs)
    result: dict[str, object] = {"n": n, "dropped_gone": dropped}
    if not n:
        return result
    agree = sum(a == h for a, h in pairs) / n
    binary = sum((a == "real") == (h == "real") for a, h in pairs) / n
    p_ai = Counter(a for a, _ in pairs)
    p_h = Counter(h for _, h in pairs)
    pe_kappa = sum((p_ai[k] / n) * (p_h[k] / n) for k in LABELS)
    pi = {k: (p_ai[k] + p_h[k]) / (2 * n) for k in LABELS}
    pe_ac1 = sum(value * (1 - value) for value in pi.values()) / (len(LABELS) - 1)
    result.update(
        {
            "percent_agreement": round(agree, 4),
            "binary_agreement": round(binary, 4),
            "kappa": round((agree - pe_kappa) / (1 - pe_kappa), 4) if pe_kappa < 1 else 1.0,
            "ac1": round((agree - pe_ac1) / (1 - pe_ac1), 4) if pe_ac1 < 1 else 1.0,
            "ai_real_human_not": sum(a == "real" and h != "real" for a, h in pairs),
            "human_real_ai_not": sum(h == "real" and a != "real" for a, h in pairs),
        }
    )
    return result


def agreement_report(ai: dict[str, str], human: dict[str, str], manifest: list[dict]) -> dict:
    """Protocol §9.2-§9.3: agreement per group, per stratum screen, decoy trigger.

    A stratum's AI labels stand with at most one disagreement and no single-source
    item flipped between real and not real; otherwise humans label the stratum.
    If the AI names an agent on two or more decoys the human calls ``none``, the
    stack's audit is doubled.
    """
    items = {
        row["item_id"]: row for row in manifest if row["item_id"] in ai and row["item_id"] in human
    }

    def subset(ids: set[str]) -> tuple[dict[str, str], dict[str, str]]:
        return {i: ai[i] for i in ids}, {i: human[i] for i in ids}

    report: dict[str, object] = {"overall": agreement(*subset(set(items)))}
    groups: dict[str, dict] = {}
    by_group: dict[str, set[str]] = defaultdict(set)
    for item_id, row in items.items():
        by_group[row.get("audit_group") or row["stratum"]].add(item_id)
    for group, ids in sorted(by_group.items()):
        groups[group] = agreement(*subset(ids))
    report["groups"] = groups
    weights: dict[str, float] = defaultdict(float)
    seen: set[tuple[str, str]] = set()
    for row in items.values():
        group = row.get("audit_group") or row["stratum"]
        key = (row["stratum"], row.get("substratum", ""))
        if group == "D" or key in seen or not str(row.get("population") or "").strip():
            continue
        seen.add(key)
        weights[group] += float(row["population"])
    total = sum(weights.values())
    if total:
        report["weighted_percent_agreement"] = round(
            sum(
                weights[g] / total * float(groups[g].get("percent_agreement") or 0) for g in weights
            ),
            4,
        )
    strata: dict[str, dict] = {}
    by_stratum: dict[str, list[str]] = defaultdict(list)
    for item_id, row in items.items():
        if (row.get("audit_group") or row["stratum"]) != "D":
            by_stratum[row["stratum"]].append(item_id)
    for stratum, ids in sorted(by_stratum.items()):
        disagreements = 0
        sole_flip = False
        for item_id in ids:
            a, h = normalize_label(ai[item_id]), normalize_label(human[item_id])
            if "gone" in (a, h) or a == h:
                continue
            disagreements += 1
            if items[item_id].get("substratum") == "sole" and (a == "real") != (h == "real"):
                sole_flip = True
        stand = disagreements <= 1 and not sole_flip
        strata[stratum] = {
            "n": len(ids),
            "disagreements": disagreements,
            "sole_flip": sole_flip,
            "verdict": "AI labels stand" if stand else "humans label the stratum",
        }
    report["strata"] = strata
    decoy_ids = [i for i, row in items.items() if (row.get("audit_group") or row["stratum"]) == "D"]
    named = sum(
        normalize_label(ai[i]) in {"real", "other"} and normalize_label(human[i]) == "none"
        for i in decoy_ids
    )
    report["decoys"] = {
        "n": len(decoy_ids),
        "ai_named_agent_human_none": named,
        "verdict": "double the audit" if named >= 2 else "ok",
    }
    return report


# --- write-back into a new pack version (L-1, L-2) --------------------------------

_SECONDARY_SOURCES = {"gitignore"}


def apply_scores(catalogue: dict, scores: list[dict], version: str) -> tuple[dict, list[str]]:
    """Return a new catalogue version whose sampled rules carry measured validation.

    Precision is kept per (rule, evidence source): a rule that matches committed
    files and ``.gitignore`` lines gets both figures, and only a committed-file
    (or other primary-source) figure can change its confidence class. A pooled
    stratum (several rules) is recorded as ``pooled`` and never changes a class.
    The input is not modified: frozen versions never change.
    """
    updated = json.loads(json.dumps(catalogue))
    updated["version"] = version
    by_key: dict[tuple[str, str], dict] = {}
    report: list[str] = []
    for item in scores:
        if item.get("held_out"):
            report.append(
                f"{item['stratum']}: held-back evidence, not applied to rules "
                f"(precision {item.get('precision')}, n {item.get('n')})"
            )
            continue
        source = item.get("source") or "any"
        if "," in source:
            raise ValueError(
                f"stratum {item['stratum']!r} mixes evidence sources ({source}); "
                "precision must be measured per source"
            )
        for rule_id in item["rule_ids"]:
            key = (rule_id, source)
            if key in by_key:
                raise ValueError(
                    f"rule {rule_id!r} is scored in more than one stratum for source "
                    f"{source!r} ({by_key[key]['stratum']}, {item['stratum']}); split or merge them"
                )
            by_key[key] = item
    per_rule: dict[str, dict[str, dict]] = defaultdict(dict)
    for (rule_id, source), item in by_key.items():
        per_rule[rule_id][source] = item
    for rule in updated["rules"]:
        entries = per_rule.get(rule["id"])
        if not entries:
            continue
        by_source = {}
        primary: dict | None = None
        for source, item in sorted(entries.items()):
            pooled = len(item["rule_ids"]) > 1
            by_source[source] = {
                "status": "pooled" if pooled else "measured",
                "precision": item["precision"],
                "ci95": item["ci95"],
                "n": item["n"],
                "stratum": item["stratum"],
                "sheet": item["sheet"],
            }
            decided = bool(item.get("n"))  # no decided labels: nothing to change a class on
            if decided and not pooled and source not in _SECONDARY_SOURCES and primary is None:
                primary = item
        measured = any(entry["status"] == "measured" for entry in by_source.values())
        rule["provenance"]["validation"] = {
            "status": "measured" if measured else "pooled",
            "by_source": by_source,
        }
        if primary is not None:
            previous = rule["confidence"]["class"]
            rule["confidence"]["class"] = primary["gate"]
            if previous != primary["gate"]:
                report.append(
                    f"{rule['id']}: {previous} -> {primary['gate']} "
                    f"(precision {primary['precision']}, lower bound {primary['ci95'][0]})"
                )
    return updated, report


# --- the engineered audit sample (protocol §4) -------------------------------------

AUDIT_SIZES = {"V": 50, "H": 25, "C": 10, "D": 15}
AUDIT_SOLE_SHARE = 2 / 3


def _spread(total: int, names: list[str]) -> dict[str, int]:
    base, extra = divmod(total, len(names)) if names else (0, 0)
    return {name: base + (1 if index < extra else 0) for index, name in enumerate(sorted(names))}


def audit_sample(
    manifest: list[dict],
    *,
    groups: dict[str, str],
    decoys: list[dict],
    pulse: str,
    stack: str,
    scan_date: str = "",
    sizes: dict[str, int] | None = None,
) -> list[dict]:
    """The blind human audit: 50 vague, 25 headline, 10 clear-cut, 15 decoys.

    ``groups`` maps each stratum to ``V``, ``H`` or ``C``. Vague and headline items
    come from the precision sample's main items, about two thirds single-source;
    clear-cut items from C strata; decoys from repos the detector did not count.
    """
    size = {**AUDIT_SIZES, **(sizes or {})}  # the pilot uses V=20, D=5 (protocol §10)
    main = [row for row in manifest if not _truthy(row.get("reserve"))]
    picked: list[dict] = []
    for group in ("V", "H", "C"):
        strata = sorted({name for name, kind in groups.items() if kind == group})
        for stratum, n in _spread(size[group], strata).items():
            rows = sorted(
                (row for row in main if row["stratum"] == stratum),
                key=lambda row: str(row["item_id"]),
            )
            random.Random(stratum_seed(pulse, stack, f"audit|{stratum}")).shuffle(rows)
            sole = [row for row in rows if row.get("substratum") == "sole"]
            rest = [row for row in rows if row.get("substratum") != "sole"]
            n_sole = min(len(sole), round(n * AUDIT_SOLE_SHARE) if group != "C" else n)
            n_rest = min(len(rest), n - n_sole)
            n_sole = min(len(sole), n - n_rest)
            for row in sole[:n_sole] + rest[:n_rest]:
                picked.append({**row, "audit_group": group})
    pool = sorted(
        decoys, key=lambda row: (row["repo"], json.dumps(row["evidence"], sort_keys=True))
    )
    random.Random(stratum_seed(pulse, stack, "audit|decoys")).shuffle(pool)
    for index, row in enumerate(pool[: size["D"]], start=1):
        picked.append(
            {
                **row,
                "item_id": f"{stack}:D:{index:03d}",
                "stratum": "D",
                "substratum": "decoy",
                "audit_group": "D",
                "reserve": False,
                "where": row.get("where")
                or location(row["repo"], row["channel"], row["evidence"], scan_date),
            }
        )
    return picked


# --- drawing from a stored run ---------------------------------------------------


def _matches(group: dict, row: dict) -> bool:
    if group.get("rule_ids") and row["rule_id"] not in group["rule_ids"]:
        return False
    if group.get("source") and row["source"] != group["source"]:
        return False
    if group.get("exclude_source") and row["source"] == group["exclude_source"]:
        return False
    return True


def headline_names(pack) -> frozenset[str] | None:
    """Family names that count toward coding-agent adoption (None for schema v1).

    Names, not ids: under pack ``2026-11-15`` adjacent families carry the family id
    ``aider`` (builder bug D-3), but their names are right.
    """
    from detect.packs import HEADLINE_CATEGORIES

    if pack.schema_version < 2:
        return None
    return frozenset(f.name for f in pack.families if f.category in HEADLINE_CATEGORIES)


def build_candidates(
    rows: list[dict], groups: dict | None, *, headline_names: frozenset[str] | None
) -> list[dict]:
    """Assign strata and single-source flags to stored evidence rows.

    Review evidence enters only strata marked ``"review": true`` (the separate AI
    code review line) and never counts as corroboration for another stratum.
    """
    named = (groups or {}).get("strata")
    kept: list[dict] = []
    for row in rows:
        if headline_names is not None and row["family"] not in headline_names:
            continue  # "count narrowly": adjacent, watch and other non-agent families
        review = row.get("semantics") == "review_participation"
        row["held_out"] = bool(row.get("held_out"))
        if row["held_out"]:
            row["stratum"] = HELD_OUT_STRATUM  # D-18: its own stratum, whatever the groups say
        elif named:
            row["stratum"] = next(
                (
                    name
                    for name, group in named.items()
                    if bool(group.get("review")) == review and _matches(group, row)
                ),
                None,
            )
        else:
            surface = row["source"] if row["channel"] == "file" else row["channel"]
            row["stratum"] = None if review else f"{row['family']}|{surface}"
        row["review"] = review
        kept.append(row)
    keys: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in kept:
        if not row["review"] and not row["held_out"]:
            fallback = f"other:{row['rule_id']}:{row['source']}"
            keys[(row["repo"], row["family"])].add(row["stratum"] or fallback)
    candidates = []
    for row in kept:
        if row["stratum"] is None:
            continue
        counted = keys.get((row["repo"], row["family"]), set())
        if row["review"] or row["held_out"]:
            row["sole"] = counted == set()  # neither one counts, so neither corroborates
        else:
            row["sole"] = counted == {row["stratum"]}
        candidates.append(row)
    return candidates


def draw_candidates(
    run_id: int, groups: dict | None
) -> tuple[list[dict], str]:  # pragma: no cover - needs a database
    """Counted evidence of a run, with strata; also review evidence (for review strata)
    and held-back ``.gitignore`` evidence (for the held-back stratum)."""
    import sqlalchemy as sa

    from detect.gitignore import _classify
    from detect.packs import load_pack_file

    engine = sa.create_engine(os.environ["DATABASE_URL"])
    root = Path(__file__).resolve().parents[1]
    with engine.connect() as connection:
        run = connection.execute(
            sa.text("SELECT finished_at, created_at FROM runs WHERE id = :run"), {"run": run_id}
        ).one()
        evidence = connection.execute(
            sa.text(
                "SELECT de.family_name, de.channel, de.rule_id, de.pack_version,"
                " de.evidence_semantics, i.full_name, de.evidence"
                " FROM detection_evidence de JOIN run_items i"
                " ON i.run_id = de.run_id AND i.repo_id = de.repo_id"
                " WHERE de.run_id = :run AND de.family_name IS NOT NULL AND de.channel <> 'bot'"
                " AND de.agent <> 'Generic' AND de.is_current"
                " AND (coalesce((de.metric_eligibility->>'current_presence')::boolean, false)"
                " OR coalesce((de.evidence->>'normalized_only')::boolean, false))"
            ),
            {"run": run_id},
        ).all()
    scan_date = (run.finished_at or run.created_at).date().isoformat()
    names: dict[str, frozenset[str] | None] = {}
    rows: list[dict] = []
    for family, channel, rule_id, pack_version, semantics, repo, raw in evidence:
        if pack_version not in names:
            names[pack_version] = headline_names(
                load_pack_file(root / "packs" / f"{pack_version}.json")
            )
        if names[pack_version] is not None and family not in names[pack_version]:
            continue
        item = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        source = item.get("source", "tree") if channel == "file" else channel
        line_class = ""
        if source == "gitignore":
            line_class = item.get("gitignore_class") or _classify(str(item.get("path") or ""))
        rows.append(
            {
                "family": family,
                "channel": channel,
                "rule_id": rule_id,
                "source": source,
                "repo": repo,
                "evidence": item,
                "line_class": line_class,
                "semantics": semantics,
                "run_id": run_id,
                "pack_version": pack_version,
                "held_out": bool(item.get("normalized_only")),
            }
        )
    return build_candidates(rows, groups, headline_names=None), scan_date


def draw_decoys(
    run_id: int, scan_date: str = ""
) -> list[dict]:  # pragma: no cover - needs a database
    """Repos the detector did not count: every non-bot row is a ``Generic`` marker."""
    import sqlalchemy as sa

    engine = sa.create_engine(os.environ["DATABASE_URL"])
    with engine.connect() as connection:
        rows = connection.execute(
            sa.text(
                "SELECT DISTINCT ON (i.full_name) i.full_name, de.channel, de.evidence"
                " FROM detection_evidence de JOIN run_items i"
                " ON i.run_id = de.run_id AND i.repo_id = de.repo_id"
                " WHERE de.run_id = :run AND de.agent = 'Generic' AND de.repo_id IN ("
                "   SELECT repo_id FROM detection_evidence WHERE run_id = :run AND channel <> 'bot'"
                "   GROUP BY repo_id HAVING bool_and(agent = 'Generic'))"
                " ORDER BY i.full_name, de.id"
            ),
            {"run": run_id},
        ).all()
    decoys = []
    for repo, channel, raw in rows:
        evidence = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        where = location(repo, channel, evidence, scan_date)
        decoys.append({"repo": repo, "channel": channel, "evidence": evidence, "where": where})
    return decoys


def _write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            evidence = row.get("evidence", "")
            if isinstance(evidence, dict):
                evidence = json.dumps(evidence, sort_keys=True)[:400]
            writer.writerow({**row, "evidence": evidence})


def _read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def summarize(path: Path, out: Path | None = None) -> None:
    scores = score_sheet(path)
    print(f"{'stratum':40s} {'n':>4s} {'precision':>9s} {'95% CI':>15s} {'conserv.':>8s} gate")
    for item in scores:
        low, high = item["ci95"]
        precision = item["precision"] if item["precision"] is not None else float("nan")
        conservative = item["precision_conservative"] or float("nan")
        print(
            f"{item['stratum']:40s} {item['n']:4d} {precision:9.3f} "
            f"[{low:.3f}, {high:.3f}] {conservative:8.3f} {item['gate']}"
        )
    if out is not None:
        out.write_text(json.dumps(scores, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {len(scores)} scored strata to {out}")


def main() -> int:  # pragma: no cover - thin CLI over tested functions
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    draw_cmd = sub.add_parser("draw")
    draw_cmd.add_argument("--run", type=int, required=True)
    draw_cmd.add_argument("--stack", required=True)
    draw_cmd.add_argument(
        "--pulse", required=True, help="beacon pulse published after the protocol freeze"
    )
    draw_cmd.add_argument("--groups", type=Path, help="frozen JSON of named strata")
    draw_cmd.add_argument("--out", type=Path, required=True)
    draw_cmd.add_argument("--decoys-out", type=Path, help="also write the decoy pool")
    audit_cmd = sub.add_parser("audit")
    audit_cmd.add_argument("--manifest", type=Path, required=True)
    audit_cmd.add_argument("--groups", type=Path, required=True, help="strata with group V/H/C")
    audit_cmd.add_argument("--decoys", type=Path, required=True)
    audit_cmd.add_argument("--pulse", required=True)
    audit_cmd.add_argument("--stack", required=True)
    audit_cmd.add_argument("--out", type=Path, required=True)
    audit_cmd.add_argument("--sizes", help="override group sizes, e.g. V=20,D=5 for the pilot")
    sheet_cmd = sub.add_parser("rater-sheet")
    sheet_cmd.add_argument("--manifest", type=Path, required=True)
    sheet_cmd.add_argument("--rater", required=True)
    sheet_cmd.add_argument("--pulse", required=True)
    sheet_cmd.add_argument("--out", type=Path, required=True)
    sheet_cmd.add_argument(
        "--key-out", type=Path, required=True, help="the opaque-id key; keep it from raters"
    )
    score = sub.add_parser("score")
    score.add_argument("--sheet", type=Path, required=True)
    score.add_argument("--out", type=Path, help="write per-stratum scores as JSON")
    agree_cmd = sub.add_parser("agree")
    agree_cmd.add_argument("--ai", type=Path, required=True)
    agree_cmd.add_argument("--human", type=Path, required=True)
    agree_cmd.add_argument("--manifest", type=Path, help="audit manifest: per-group report")
    agree_cmd.add_argument(
        "--key", type=Path, action="append", help="rater-sheet key(s) to map opaque ids back"
    )
    apply_cmd = sub.add_parser("apply")
    apply_cmd.add_argument("--catalogue", type=Path, required=True)
    apply_cmd.add_argument("--scores", type=Path, required=True)
    apply_cmd.add_argument("--version", required=True, help="the NEW pack version")
    apply_cmd.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "score":
        summarize(args.sheet, args.out)
        return 0
    if args.command == "agree":
        key = [row for path in args.key or [] for row in _read_csv(path)]
        ai_rows, human_rows = _read_csv(args.ai), _read_csv(args.human)
        if key:
            ai_rows, human_rows = unblind(ai_rows, key), unblind(human_rows, key)
        ai = {row["item_id"]: row["label"] for row in ai_rows}
        human = {row["item_id"]: row["label"] for row in human_rows}
        if args.manifest:
            print(json.dumps(agreement_report(ai, human, _read_csv(args.manifest)), indent=2))
        else:
            print(json.dumps(agreement(ai, human), indent=2))
        return 0
    if args.command == "rater-sheet":
        sheet, key = rater_sheet(_read_csv(args.manifest), rater_id=args.rater, pulse=args.pulse)
        _write_csv(args.out, RATER_COLUMNS, sheet)
        _write_csv(args.key_out, KEY_COLUMNS, key)
        print(f"wrote {len(sheet)} items for {args.rater} to {args.out}, key to {args.key_out}")
        return 0
    if args.command == "audit":
        strata = json.loads(args.groups.read_text(encoding="utf-8"))["strata"]
        kinds = {name: str(spec.get("group", "")).upper() for name, spec in strata.items()}
        decoys = [
            {**row, "evidence": json.loads(row["evidence"] or "{}")}
            for row in _read_csv(args.decoys)
        ]
        audit = audit_sample(
            _read_csv(args.manifest),
            groups={name: kind for name, kind in kinds.items() if kind in {"V", "H", "C"}},
            decoys=decoys,
            pulse=args.pulse,
            stack=args.stack,
            sizes=(
                {
                    key.strip().upper(): int(value)
                    for key, value in (part.split("=") for part in args.sizes.split(","))
                }
                if args.sizes
                else None
            ),
        )
        _write_csv(args.out, [*MANIFEST_COLUMNS, "audit_group"], audit)
        print(f"wrote {len(audit)} audit items to {args.out}")
        shapes = decoy_link_shapes(audit)
        if shapes:
            print(f"warning: only decoys link to {shapes}; raters could pick them out (L-8)")
        return 0
    if args.command == "apply":
        catalogue = json.loads(args.catalogue.read_text(encoding="utf-8"))
        if catalogue.get("version") == args.version:
            parser.error("apply writes a new version; frozen packs never change")
        scores = json.loads(args.scores.read_text(encoding="utf-8"))
        updated, report = apply_scores(catalogue, scores, args.version)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(updated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        for line in report:
            print(line)
        print(f"wrote {args.out} ({len(report)} confidence changes)")
        return 0
    groups = json.loads(args.groups.read_text(encoding="utf-8")) if args.groups else None
    candidates, scan_date = draw_candidates(args.run, groups)
    sizes = {
        name: int(spec.get("size", AUDIT_SIZES["C"]))
        for name, spec in ((groups or {}).get("strata") or {}).items()
        if spec.get("audit_only")
    }
    manifest = allocate(
        candidates, pulse=args.pulse, stack=args.stack, scan_date=scan_date, stratum_sizes=sizes
    )
    _write_csv(args.out, MANIFEST_COLUMNS, manifest)
    if args.decoys_out:
        _write_csv(
            args.decoys_out,
            ["repo", "channel", "evidence", "where"],
            draw_decoys(args.run, scan_date),
        )
    main_items = sum(not row["reserve"] for row in manifest)
    strata = len({row["stratum"] for row in manifest})
    print(f"wrote {main_items} items (+{len(manifest) - main_items} reserve) in {strata} strata")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
