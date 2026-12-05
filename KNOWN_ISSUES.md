# Known Data Issues — Integrated Corpora

This file tracks data-quality issues in the four integrated per-stack CSVs
(`integrated_datasets/corpus_integrated_<stack>_*.csv`) that **cannot be
fixed on our side** — they require action from the stack owner who ran
detection.

Each section below lists what *that stack's owner* needs to do.

---

## Go

**Owner action required — rerun detect with GitHub metadata enrichment turned on.**

The Go detect-3 run skipped the step that fetches repo metadata from GitHub.
The following columns in `stacks_data/GO/gitcorpus-detect-3-2026-11-15-repos-go.csv`
are currently empty for every row:

- `pushed_at` — when the repo last received a push
- `license_spdx` — the repo's open-source license (MIT, Apache-2.0, etc.)

**What breaks in the dashboard without these fields:**

- "Active in last 90 days" filter shows every Go repo as inactive.
- No license-based comparison is possible for Go.
- `days_since_push` and `is_active_last_90d` are computed from `pushed_at`, so both are blank/false.

**What's already OK for Go:**

- `language` (real GitHub primary language — 19 distinct values incl. polyglot repos)
- `repo_created_at` (used for repo-age calculations)
- `archived` flag
- All AI-signal fields (agents, adoption level, evidence counts)

---

## Rust

**Owner action required — stop overwriting the `language` column with the stack name.**

The Rust detect-166 run writes `language = "Rust"` for every row. This loses GitHub's real primary-language signal — we can't tell which Rust repos are actually polyglot (Rust + TypeScript, Rust + Python, etc.).

- Expected: 19+ distinct values (like Go has today).
- Actual: 1 value (`Rust`) or blank.

**What breaks in the dashboard:**

- No cross-stack polyglot comparison for Rust.
- "Primary language detected" filter is useless for Rust rows.

**What's already OK for Rust:**

- `pushed_at`, `license_spdx`, `repo_created_at`, `archived` — all correctly populated.
- All AI-signal fields.

---

## Python

**Owner action required — rerun detect with the full GitHub metadata enrichment pass. This stack is the most affected.**

The Python detect-6 run skipped **most** of the GitHub-metadata enrichment. The following columns in `stacks_data/PYTHON/gitcorpus-detect-6-2026-11-15-repos (1).csv` are empty for every row:

- `pushed_at` — when the repo last received a push
- `license_spdx` — the repo's license
- `language` — GitHub's primary-language classification
- `repo_created_at` — when the repo was created on GitHub

**What breaks in the dashboard without these fields:**

- "Active in last 90 days" filter shows every Python repo as inactive.
- No license-based comparison is possible for Python.
- No polyglot / cross-language comparison for Python.
- `repo_age_days`, `age_at_adoption_days`, `days_since_push`, `is_active_last_90d` are all blank.
- Any chart that plots adoption against repo age excludes Python entirely.

**What's already OK for Python:**

- `archived` flag.
- All AI-signal fields (agents, adoption level, evidence counts).
- Country / geo fields.

---

## Java

**Owner action required — stop overwriting the `language` column with the stack name.**

Same issue as Rust: the Java detect-10 run writes `language = "Java"` for every row. Real GitHub primary-language signal is lost.

- Expected: multiple distinct values (polyglot Java+Kotlin, Java+Scala, etc.).
- Actual: 1 value (`Java`).

**What breaks in the dashboard:**

- No cross-stack polyglot comparison for Java.
- "Primary language detected" filter is useless for Java rows.

**What's already OK for Java:**

- `pushed_at` (100% populated)
- `license_spdx` (74% populated — remaining 26% is real, those repos have no detectable license)
- `repo_created_at`, `archived`
- All AI-signal fields.

---

## Summary table

| Stack  | pushed_at | license_spdx | language          | repo_created_at | What to do                                 |
|--------|-----------|--------------|-------------------|-----------------|---------------------------------------------|
| Go     | missing   | missing      | OK                | OK              | Rerun detect-3 with metadata enrichment.    |
| Rust   | OK        | OK           | hardcoded "Rust"  | OK              | Stop overwriting `language` with stack name. |
| Python | missing   | missing      | missing           | missing         | Rerun detect-6 with full metadata enrichment. |
| Java   | OK        | partial (OK) | hardcoded "Java"  | OK              | Stop overwriting `language` with stack name. |

---

## Interim mitigation

If re-running detect is not possible before the thesis deadline, we can
backfill the missing GitHub metadata directly via the GitHub REST API
(`GET /repos/{owner}/{name}`). Scope:

- Go: ~11,293 calls (~2.5 h at the 5,000/hr authenticated rate limit)
- Python: ~45,376 calls (~9–10 h)

A backfill script would write a sidecar CSV per stack that the build script joins in. This is the last-resort fallback — proper fix is for each stack owner to rerun detect with enrichment on.
