"""Unified GitHub-metadata backfill for Python + Go (GraphQL).

Fetches the missing dashboard-critical fields in minimum time:

  - **Python** (~45,376 repos, ~45 min): ``pushed_at``, ``license_spdx``,
    ``primary_language``, ``repo_created_at``, ``is_archived``.
  - **Go**    (~11,293 repos, ~10 min): ``is_archived`` only (other fields
    were already fixed by the owner's rerun CSV on 2026-12-06).

Both stacks are handled by one script, batched 50 repos per GraphQL request
(~1 point each → ~5,000 quota points/hr budget). Serial by default. Each
stack has its own sidecar — kill/rerun is safe.

Usage:

    export GITHUB_TOKEN=ghp_...
    python scripts/backfill_github_metadata.py                 # both stacks
    python scripts/backfill_github_metadata.py --stack python  # just Python
    python scripts/backfill_github_metadata.py --stack go      # just Go
    python scripts/backfill_github_metadata.py --status        # progress
    python scripts/backfill_github_metadata.py --apply         # patch CSVs

The ``--apply`` step creates a timestamped backup next to each integrated
CSV and re-derives ``days_since_push`` / ``is_active_last_90d`` /
``repo_age_days`` from the newly-fetched ``pushed_at`` / ``repo_created_at``.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path("/Users/mano/Desktop/e2e-tool")

STACKS = {
    "python": {
        "repo_list": ROOT / "stacks_data/PYTHON/gitcorpus-detect-6-2026-11-15-repos (1).csv",
        "integrated": ROOT / "integrated_datasets/corpus_integrated_python_20261205_203806.csv",
        "sidecar":    ROOT / "stacks_data/PYTHON/python_github_backfill.csv",
        "fetch_fields": ["pushed_at", "license_spdx", "primary_language",
                         "repo_created_at", "is_archived"],
    },
    "go": {
        "repo_list": ROOT / "stacks_data/GO/gitcorpus-detect-3-2026-11-15-repos-go.csv",
        "integrated": ROOT / "integrated_datasets/corpus_integrated_go_20261205_203806.csv",
        "sidecar":    ROOT / "stacks_data/GO/go_github_backfill.csv",
        "fetch_fields": ["is_archived"],
    },
    "java": {
        "repo_list": ROOT / "stacks_data/JAVA/gitcorpus-detect-10-2026-11-15-repos.csv",
        "integrated": ROOT / "integrated_datasets/corpus_integrated_java_20261205_203806.csv",
        "sidecar":    ROOT / "stacks_data/JAVA/java_github_backfill.csv",
        "fetch_fields": ["pushed_at"],
    },
    "rust": {
        "repo_list": ROOT / "stacks_data/RUST/gitcorpus-detect-166-2026-11-15-repos.csv",
        "integrated": ROOT / "integrated_datasets/corpus_integrated_rust_20261205_203806.csv",
        "sidecar":    ROOT / "stacks_data/RUST/rust_github_backfill.csv",
        "fetch_fields": ["pushed_at"],
    },
}

SIDECAR_COLUMNS = [
    "full_name",
    "pushed_at",
    "license_spdx",
    "primary_language",
    "repo_created_at",
    "is_archived",
    "http_status",
    "fetched_at",
]

GRAPHQL_URL   = "https://api.github.com/graphql"
DEFAULT_BATCH = 50
MAX_RETRIES   = 3


# ─────────────────────────────────────────────────────────────── sidecar io
def read_sidecar(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    out: dict[str, dict[str, str]] = {}
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            fn = (row.get("full_name") or "").strip()
            if fn:
                out[fn] = row
    return out


def append_sidecar_rows(path: Path, rows: list[dict[str, str]]) -> None:
    if not rows:
        return
    is_new = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SIDECAR_COLUMNS)
        if is_new:
            w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in SIDECAR_COLUMNS})


# ────────────────────────────────────────────────────────────── graphql api
def build_query(full_names: list[str]) -> tuple[str, dict[str, str]]:
    parts = ["query {"]
    alias_map: dict[str, str] = {}
    for i, fn in enumerate(full_names):
        owner, _, name = fn.partition("/")
        if not owner or not name:
            continue
        alias = f"r{i}"
        o = json.dumps(owner)
        n = json.dumps(name)
        parts.append(
            f"  {alias}: repository(owner: {o}, name: {n}) "
            "{ pushedAt createdAt isArchived "
            "primaryLanguage { name } "
            "licenseInfo { spdxId } }"
        )
        alias_map[alias] = fn
    parts.append("  rateLimit { remaining resetAt cost }")
    parts.append("}")
    return "\n".join(parts), alias_map


def graphql_post(query: str, token: str) -> tuple[int, dict | None, dict]:
    payload = json.dumps({"query": query}).encode("utf-8")
    req = urllib.request.Request(
        GRAPHQL_URL, data=payload, method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "gitcorpus-backfill/2.0",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return resp.status, body, dict(resp.headers)
    except urllib.error.HTTPError as e:
        try:
            headers = dict(e.headers) if e.headers else {}
        except Exception:
            headers = {}
        try:
            body = json.loads(e.read().decode("utf-8")) if e.fp else None
        except Exception:
            body = None
        return e.code, body, headers
    except urllib.error.URLError as e:
        print(f"    URLError: {e.reason}", file=sys.stderr)
        return 0, None, {}
    except Exception as e:
        print(f"    network error: {type(e).__name__}: {e}", file=sys.stderr)
        return 0, None, {}


def respect_rate_limit(body: dict | None) -> None:
    if not body or "data" not in body or not body["data"]:
        return
    rl = body["data"].get("rateLimit") or {}
    remaining = rl.get("remaining")
    reset_at  = rl.get("resetAt")
    if remaining is None or reset_at is None:
        return
    if remaining <= 10:
        try:
            reset_dt = datetime.fromisoformat(reset_at.replace("Z", "+00:00"))
            wait = max(0, int(reset_dt.timestamp() - time.time())) + 5
        except Exception:
            wait = 60
        print(f"  rate-limit: {remaining} left; sleeping {wait}s until reset",
              file=sys.stderr)
        time.sleep(wait)


def fetch_batch(full_names: list[str], token: str) -> list[dict[str, str]]:
    query, alias_map = build_query(full_names)

    last_status, last_body = 0, None
    for attempt in range(1, MAX_RETRIES + 1):
        status, body, headers = graphql_post(query, token)
        last_status, last_body = status, body
        if status == 200 and body and "data" in body and body["data"] is not None:
            break
        if status in (502, 503, 504, 0):
            wait = 2 ** attempt
            print(f"    transient {status}; retry {attempt}/{MAX_RETRIES} in {wait}s",
                  file=sys.stderr)
            time.sleep(wait)
            continue
        if status in (403, 429):
            print(f"    {status} secondary rate limit; sleeping 60s", file=sys.stderr)
            time.sleep(60)
            continue
        break

    now = datetime.now(UTC).isoformat(timespec="seconds")

    if last_status != 200 or not last_body or not last_body.get("data"):
        err_code = str(last_status) if last_status else "net_error"
        if last_status == 0:
            return []
        return [
            {"full_name": fn, "http_status": err_code, "fetched_at": now}
            for fn in full_names
        ]

    data = last_body["data"]
    respect_rate_limit(last_body)

    out: list[dict[str, str]] = []
    for alias, fn in alias_map.items():
        repo = data.get(alias)
        if isinstance(repo, dict):
            lic = repo.get("licenseInfo") or {}
            lang = repo.get("primaryLanguage") or {}
            spdx = (lic.get("spdxId") or "") if isinstance(lic, dict) else ""
            lname = (lang.get("name") or "") if isinstance(lang, dict) else ""
            out.append({
                "full_name":        fn,
                "pushed_at":        repo.get("pushedAt") or "",
                "license_spdx":     spdx,
                "primary_language": lname,
                "repo_created_at":  repo.get("createdAt") or "",
                "is_archived":      "true" if repo.get("isArchived") else "false",
                "http_status":      "200",
                "fetched_at":       now,
            })
        else:
            out.append({
                "full_name":   fn,
                "http_status": "404",
                "fetched_at":  now,
            })
    return out


# ───────────────────────────────────────────────────────────── per-stack
def fetch_stack(key: str) -> int:
    cfg = STACKS[key]
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("ERROR: GITHUB_TOKEN required", file=sys.stderr)
        return 2

    sidecar = cfg["sidecar"]
    done = read_sidecar(sidecar)
    print(f"\n[{key}] sidecar: {len(done):,} rows already fetched")

    todo: list[str] = []
    with cfg["repo_list"].open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            fn = (r.get("full_name") or "").strip()
            if fn and fn not in done:
                todo.append(fn)

    print(f"[{key}] to fetch: {len(todo):,} repos in batches of {DEFAULT_BATCH}")
    if not todo:
        print(f"[{key}] nothing to do.")
        return 0

    start = time.time()
    processed = 0
    total = (len(todo) + DEFAULT_BATCH - 1) // DEFAULT_BATCH
    for bi in range(total):
        batch = todo[bi * DEFAULT_BATCH : (bi + 1) * DEFAULT_BATCH]
        rows = fetch_batch(batch, token)
        if rows:
            append_sidecar_rows(sidecar, rows)
            processed += len(rows)
        if (bi + 1) % 5 == 0 or (bi + 1) == total:
            elapsed = time.time() - start
            rate = processed / elapsed if elapsed else 0
            eta = (len(todo) - processed) / rate if rate else 0
            last = rows[-1] if rows else {}
            print(f"  [{key}] batch {bi+1:>4}/{total}  "
                  f"{processed:,}/{len(todo):,} repos  "
                  f"{rate*3600:.0f} req/hr  "
                  f"eta {eta/60:.1f} min  "
                  f"last: {last.get('full_name','?')} → {last.get('http_status','?')}")
    return 0


def status_stack(key: str) -> None:
    cfg = STACKS[key]
    done = read_sidecar(cfg["sidecar"])
    with cfg["repo_list"].open(encoding="utf-8-sig") as f:
        total = sum(1 for _ in csv.DictReader(f))
    from collections import Counter
    statuses = Counter(r.get("http_status", "") for r in done.values())
    pct = len(done) / total * 100 if total else 0
    print(f"\n[{key}] sidecar: {len(done):,} / {total:,} ({pct:.1f}%)")
    for k, v in statuses.most_common():
        print(f"    {k or '(blank)':>10s}: {v:,}")


def apply_stack(key: str) -> None:
    cfg = STACKS[key]
    sidecar, integrated = cfg["sidecar"], cfg["integrated"]
    if not sidecar.exists():
        print(f"[{key}] sidecar not found at {sidecar}", file=sys.stderr)
        return

    bk: dict[str, dict[str, str]] = {}
    with sidecar.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("http_status") == "200":
                bk[r["full_name"]] = r
    print(f"\n[{key}] sidecar: {len(bk):,} rows with status 200")

    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    backup = integrated.with_name(integrated.stem + f".backup_{stamp}.csv")
    shutil.copy2(integrated, backup)
    print(f"[{key}] backup: {backup}")

    patch_fields = cfg["fetch_fields"]
    now = datetime.now(UTC)
    patched = {k: 0 for k in patch_fields + ["days_since_push", "is_active_last_90d",
                                              "repo_age_days", "age_at_adoption_days"]}

    rows_out: list[dict[str, str]] = []
    with integrated.open(encoding="utf-8") as fin:
        reader = csv.DictReader(fin)
        fieldnames = reader.fieldnames or []
        for row in reader:
            fn = (row.get("full_name") or "").strip()
            b = bk.get(fn)
            if b:
                for k in patch_fields:
                    v = (b.get(k) or "").strip()
                    if v and k in fieldnames:
                        row[k] = v
                        patched[k] += 1
                # Re-derive if we have new pushed_at
                pa = (b.get("pushed_at") or "").strip() if "pushed_at" in patch_fields else ""
                if pa:
                    try:
                        dt = datetime.fromisoformat(pa.replace("Z", "+00:00"))
                        days = (now - dt).days
                        if "days_since_push" in fieldnames:
                            row["days_since_push"] = str(days)
                            patched["days_since_push"] += 1
                        if "is_active_last_90d" in fieldnames:
                            row["is_active_last_90d"] = "1" if days <= 90 else "0"
                            patched["is_active_last_90d"] += 1
                    except ValueError:
                        pass
                # Re-derive repo_age_days from new repo_created_at
                rc = (b.get("repo_created_at") or "").strip() if "repo_created_at" in patch_fields else ""
                if rc:
                    try:
                        dt = datetime.fromisoformat(rc.replace("Z", "+00:00"))
                        if "repo_age_days" in fieldnames:
                            row["repo_age_days"] = str((now - dt).days)
                            patched["repo_age_days"] += 1
                        # age_at_adoption_days = first_signal_at - repo_created_at
                        fs = (row.get("first_signal_at") or "").strip()
                        if fs and "age_at_adoption_days" in fieldnames:
                            try:
                                fsdt = datetime.fromisoformat(fs.replace("Z", "+00:00"))
                                row["age_at_adoption_days"] = str(max(0, (fsdt - dt).days))
                                patched["age_at_adoption_days"] += 1
                            except ValueError:
                                pass
                    except ValueError:
                        pass
            rows_out.append(row)

    tmp = integrated.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fout:
        w = csv.DictWriter(fout, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows_out)
    shutil.move(tmp, integrated)

    print(f"[{key}] patched:")
    for k, v in patched.items():
        if v:
            print(f"    {k:28s}: {v:,}")


# ────────────────────────────────────────────────────────────────── entry
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stack",  choices=["python", "go", "java", "rust", "all"], default="all")
    ap.add_argument("--apply",  action="store_true", help="patch integrated CSVs")
    ap.add_argument("--status", action="store_true", help="show fetch progress")
    args = ap.parse_args()

    targets = ["python", "go", "java", "rust"] if args.stack == "all" else [args.stack]

    if args.status:
        for k in targets:
            status_stack(k)
        return 0

    if args.apply:
        for k in targets:
            apply_stack(k)
        return 0

    for k in targets:
        rc = fetch_stack(k)
        if rc:
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
