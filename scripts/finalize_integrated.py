"""Finalize integrated datasets: merge owner CSVs, clamp junk dates, drop dead columns, create parallel JS-TS schema.

Actions:
  - Drop columns from ALL 5 integrated CSVs: primary_language, review_participation_count, created_at
  - Java: merge oldest_scanned_commit_at from local_files/java_add.csv; clamp years outside [2005, 2027]
  - Python: merge oldest_scanned_commit_at + history_window_commits + total_commits + history_complete; clamp years outside [2005, 2027]
  - JS-TS: also drop monorepo
  - JS-TS: emit parallel corpus_integrated_js-ts_crosscompare_<datestamp>.csv with cross-stack schema only (no JS-only columns)

Writes in place for the 5 main CSVs; creates a new file for the parallel JS-TS dataset.
"""
from __future__ import annotations

import csv
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INT_DIR = ROOT / "integrated_datasets"
LOCAL = ROOT / "local_files"

MAIN_CSVS = {
    "go":    INT_DIR / "corpus_integrated_go_20261205_203806.csv",
    "java":  INT_DIR / "corpus_integrated_java_20261205_203806.csv",
    "jsts":  INT_DIR / "corpus_integrated_js-ts_run4_20261127_132713.csv",
    "python":INT_DIR / "corpus_integrated_python_20261205_203806.csv",
    "rust":  INT_DIR / "corpus_integrated_rust_20261205_203806.csv",
}

JAVA_ADD   = LOCAL / "java_add.csv"
PYTHON_ADD = LOCAL / "python_add.csv"

DROP_ALL = {"primary_language", "review_participation_count", "created_at"}
DROP_JSTS_ONLY = {"monorepo"}

JSTS_ONLY_COLS = {"ecosystem_type", "size_stratum", "frameworks", "categories", "monorepo", "package_json_count"}

JAVA_MERGE_COLS   = ["oldest_scanned_commit_at"]
PYTHON_MERGE_COLS = ["oldest_scanned_commit_at", "history_window_commits", "total_commits", "history_complete"]

DATE_CLAMP_COLS = {"oldest_scanned_commit_at"}
DATE_MIN = "2005"
DATE_MAX = "2027"


def load_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames or [], list(reader)


def write_csv(path: Path, fieldnames, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def clamp_date(val: str) -> tuple[str, bool]:
    s = (val or "").strip()
    if not s:
        return s, False
    year = s[:4]
    if year < DATE_MIN or year > DATE_MAX:
        return "", True
    return s, False


def backup(path: Path):
    bak = path.with_suffix(path.suffix + ".bak_finalize")
    shutil.copy2(path, bak)
    return bak


def process_stack(name: str, path: Path, add_csv: Path | None, merge_cols: list[str]):
    print(f"\n── {name.upper()} ──")
    header, rows = load_csv(path)
    n_rows = len(rows)
    print(f"  loaded: {n_rows:,} rows, {len(header)} cols")

    # Load add CSV if present
    add_map = {}
    if add_csv:
        _, add_rows = load_csv(add_csv)
        for r in add_rows:
            fn = (r.get("full_name") or "").strip()
            if fn:
                add_map[fn] = r
        print(f"  add CSV: {len(add_map):,} unique full_names")

    # Determine final column order
    drop = set(DROP_ALL)
    if name == "jsts":
        drop |= DROP_JSTS_ONLY
    new_header = [c for c in header if c not in drop]
    # Append merge cols if not already in schema
    for c in merge_cols:
        if c not in new_header:
            new_header.append(c)

    merge_fill = 0
    merge_overwrite = 0
    clamp_count = 0

    for r in rows:
        # Drop columns (dict pop)
        for c in drop:
            r.pop(c, None)
        # Merge from add CSV
        if add_map:
            fn = (r.get("full_name") or "").strip()
            donor = add_map.get(fn)
            if donor:
                for c in merge_cols:
                    new_val = (donor.get(c) or "").strip()
                    if not new_val:
                        continue
                    if c in DATE_CLAMP_COLS:
                        new_val, clamped = clamp_date(new_val)
                        if clamped:
                            clamp_count += 1
                            continue
                    old_val = (r.get(c) or "").strip()
                    if not old_val:
                        merge_fill += 1
                    elif old_val != new_val:
                        merge_overwrite += 1
                    r[c] = new_val
        # Clamp existing date cols even without add-CSV (catches native junk dates)
        for c in DATE_CLAMP_COLS:
            v = (r.get(c) or "").strip()
            if v:
                clamped, did = clamp_date(v)
                if did:
                    r[c] = ""
                    clamp_count += 1

    print(f"  drop columns applied: {sorted(drop)}")
    print(f"  merge fill:     {merge_fill:,}")
    print(f"  merge overwrite:{merge_overwrite:,}")
    print(f"  clamp count:    {clamp_count:,}")

    bak = backup(path)
    print(f"  backup → {bak.name}")
    write_csv(path, new_header, rows)
    print(f"  wrote {len(rows):,} rows, {len(new_header)} cols → {path.name}")

    return new_header, rows


def write_jsts_parallel(header, rows):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = INT_DIR / f"corpus_integrated_js-ts_crosscompare_{stamp}.csv"
    cross_header = [c for c in header if c not in JSTS_ONLY_COLS]
    write_csv(out, cross_header, rows)
    print(f"\n  parallel JS-TS → {out.name}  ({len(rows):,} rows, {len(cross_header)} cols)")
    return out


def main():
    for p in [JAVA_ADD, PYTHON_ADD] + list(MAIN_CSVS.values()):
        if not p.exists():
            print(f"missing: {p}", file=sys.stderr)
            sys.exit(1)

    process_stack("go",     MAIN_CSVS["go"],     None,       [])
    process_stack("java",   MAIN_CSVS["java"],   JAVA_ADD,   JAVA_MERGE_COLS)
    process_stack("python", MAIN_CSVS["python"], PYTHON_ADD, PYTHON_MERGE_COLS)
    process_stack("rust",   MAIN_CSVS["rust"],   None,       [])

    jsts_header, jsts_rows = process_stack("jsts", MAIN_CSVS["jsts"], None, [])
    write_jsts_parallel(jsts_header, jsts_rows)

    print("\n✓ done")


if __name__ == "__main__":
    main()
