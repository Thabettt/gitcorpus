"""Second-pass cleanup on integrated CSVs: clamp impossible ratios, dedupe cross-stack overlaps, clamp pushed_at.

Operates on the 5 main integrated CSVs + the JS-TS crosscompare parallel file.
Writes in place after taking .bak_cleanup backups.

Fixes applied:
  1. commit_ratio recompute: where authored_commits > commits, clamp authored=min(authored, commits) and recompute commit_ratio = authored/commits (or 0 if commits == 0).
  2. Cross-stack dedup: for repos appearing in multiple stacks' CSVs, keep the row in whichever stack has the strongest AI evidence (score below). Drop from the other stack(s).
  3. pushed_at clamp: where pushed_at < repo_created_at, set pushed_at = repo_created_at.
"""
from __future__ import annotations

import csv
import shutil
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INT_DIR = ROOT / "integrated_datasets"

MAIN_CSVS = {
    "go":     INT_DIR / "corpus_integrated_go_20261205_203806.csv",
    "java":   INT_DIR / "corpus_integrated_java_20261205_203806.csv",
    "jsts":   INT_DIR / "corpus_integrated_js-ts_run4_20261127_132713.csv",
    "python": INT_DIR / "corpus_integrated_python_20261205_203806.csv",
    "rust":   INT_DIR / "corpus_integrated_rust_20261205_203806.csv",
}
# JSTS parallel (crosscompare) — auto-discover latest
JSTS_PARALLEL = sorted(INT_DIR.glob("corpus_integrated_js-ts_crosscompare_*.csv"))[-1]


def load_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        rdr = csv.DictReader(f)
        return rdr.fieldnames or [], list(rdr)


def write_csv(path: Path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def backup(path: Path):
    bak = path.with_suffix(path.suffix + ".bak_cleanup")
    shutil.copy2(path, bak)
    return bak


def to_int(s):
    try: return int(float(s))
    except Exception: return None


def to_float(s):
    try: return float(s)
    except Exception: return None


def fix_commit_ratio(rows):
    n_fixed = 0
    for r in rows:
        ac = to_int(r.get("authored_commits"))
        c  = to_int(r.get("commits"))
        if ac is None or c is None:
            continue
        if ac > c:
            # Clamp authored to commits; recompute ratio
            r["authored_commits"] = str(c)
            new_ratio = (c / c) if c > 0 else 0.0
            r["commit_ratio"] = f"{new_ratio:.6f}".rstrip("0").rstrip(".") or "0"
            n_fixed += 1
    return n_fixed


def score_row(r):
    """Higher = stronger evidence that THIS stack is the right home for the repo."""
    ca = (r.get("commit_adoption") or "").strip().lower()
    ap = (r.get("agentic_present") or "").strip().lower()
    cr = to_float(r.get("commit_ratio")) or 0.0
    commits = to_int(r.get("commits")) or 0
    ag_cnt = to_int(r.get("agent_count")) or 0
    score = 0
    if ca == "agentic": score += 1000
    if ap == "true":    score += 100
    score += cr * 50
    score += ag_cnt * 5
    score += min(commits, 10000) * 0.001
    return score


def clamp_pushed_at(rows):
    n = 0
    for r in rows:
        pa = (r.get("pushed_at") or "").strip()[:10]
        rc = (r.get("repo_created_at") or "").strip()[:10]
        if pa and rc and pa < rc:
            r["pushed_at"] = r["repo_created_at"]
            n += 1
    return n


def main():
    # 1 + 3: per-stack fixes (commit_ratio + pushed_at)
    print("── Per-stack fixes: commit_ratio + pushed_at ──")
    stack_data = {}
    for name, path in MAIN_CSVS.items():
        header, rows = load_csv(path)
        n_ratio   = fix_commit_ratio(rows)
        n_push    = clamp_pushed_at(rows)
        print(f"  {name:6s}  rows={len(rows):6,}  commit_ratio fixes={n_ratio:4,}  pushed_at clamps={n_push:3,}")
        stack_data[name] = {"path": path, "header": header, "rows": rows}

    # 2: cross-stack dedup
    print("\n── Cross-stack dedup ──")
    occurrences = defaultdict(list)  # full_name -> list of (stack, row_idx, score)
    for name, d in stack_data.items():
        for i, r in enumerate(d["rows"]):
            fn = (r.get("full_name") or "").strip()
            if not fn:
                continue
            occurrences[fn].append((name, i, score_row(r)))

    dupes = {fn: occ for fn, occ in occurrences.items() if len(occ) > 1}
    print(f"  distinct full_names appearing in 2+ stacks: {len(dupes)}")

    drop = {name: set() for name in stack_data}  # stack -> row indices to drop
    for fn, occ in dupes.items():
        # Sort by score desc, then stack name asc (deterministic tie-break)
        occ_sorted = sorted(occ, key=lambda t: (-t[2], t[0]))
        keeper = occ_sorted[0]
        for losing_stack, idx, _ in occ_sorted[1:]:
            drop[losing_stack].add(idx)

    for name, idxs in drop.items():
        print(f"  {name:6s}  drop {len(idxs):3,} duplicate rows")

    # 4: Apply drops and write
    print("\n── Write ──")
    for name, d in stack_data.items():
        kept = [r for i, r in enumerate(d["rows"]) if i not in drop[name]]
        bak = backup(d["path"])
        write_csv(d["path"], d["header"], kept)
        print(f"  {name:6s}  wrote {len(kept):6,} rows (was {len(d['rows']):6,})  bak→{bak.name}")

    # 5: Mirror all fixes into JSTS parallel (crosscompare)
    print("\n── JSTS parallel mirror ──")
    phdr, prows = load_csv(JSTS_PARALLEL)
    n_ratio_p = fix_commit_ratio(prows)
    n_push_p  = clamp_pushed_at(prows)
    jsts_dropped_names = set()
    for i in drop["jsts"]:
        orig_row = stack_data["jsts"]["rows"][i]
        jsts_dropped_names.add((orig_row.get("full_name") or "").strip())
    kept_parallel = [r for r in prows if (r.get("full_name") or "").strip() not in jsts_dropped_names]
    bak = backup(JSTS_PARALLEL)
    write_csv(JSTS_PARALLEL, phdr, kept_parallel)
    print(f"  parallel  rows={len(kept_parallel):6,}  commit_ratio fixes={n_ratio_p:4,}  pushed_at clamps={n_push_p:3,}  dropped={len(prows)-len(kept_parallel)}  bak→{bak.name}")

    print("\n✓ done")


if __name__ == "__main__":
    main()
