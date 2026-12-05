# 05 — Corpora and imports: how run #87 came to exist

[← index](README.md) · [← 04 Geo resolution](04-geo-resolution.md) · [06 Trace packs →](06-trace-packs.md)

A detection never searches; it scans the `run_items` of a finished `find` run ([07 §7.4](07-api-detection.md)). There are three ways to get such a run: a live Find ([03](03-find-pipeline.md)), a **repo-list import**, or a corpus that names one of those. Run #87 — the 17,757-repo frozen corpus behind detection #166 — is an import. This file explains the import path, what it does and does not carry, and the lineage from live search #9 to detection #166.

Code: `serve/repo_import.py`, `serve/corpora.py`, `serve/detect.py` (`POST /detections/new`), `serve/runs.py` (`_resolved_negative_ids`). Docs: `design/methodology.md` (run register, B-8), `docs/development-log.md`.

---

## 5.1 Lineage of the Rust corpus

```
run #9   (find, 2026-10-07)   created:>=2025-02-24 language:rust
                              + min_stars 4, min_commits 50, min_language_bytes 175000
                              → 38,833 found → 21,503 → 17,795 exported         ── corpus "Rust Corpus 7th October 2026" (#4)
repos_rust.csv (2026-10-07)   17,757 rows: repo,stars,forks,commits,lang_bytes,url
                              (same frame measured ~12 h apart: run #9 has 49 repos the file lacks,
                               the file 11 that run #9 lacks — net 38)
run #41  (find/import, 2026-10-14)  "import: repos_rust.csv", 17,757 rows   ── corpus "initial rust corpus collected on October 6 2026" (#5)
         └─ detection #3 (API, v1)  stopped at 1,359/17,757 — the route-decision measurement
run #87  (find/import, 2026-10-16)  "import: repos_rust.csv", 17,757 rows, skipped 0
         ├─ #88 #92 #93 #94 #95 #96 #97   git, pack 2026-10-14   (transport rebuild: cancelled/failed)
         ├─ #99   git, 2026-10-14   partial (54 dead)   3,816,399 rows
         ├─ #101  git, 2026-10-19   partial (58 dead)   3,036,007 rows
         ├─ #155  api pool4, 2026-10-19 (v1)            cancelled at 7,245
         ├─ #163  api pool4, 2026-11-15 full            cancelled
         ├─ #164  api pool4, 2026-11-15 full            failed: orphaned (restart)
         ├─ #165  api pool4, 2026-11-15 full            failed: orphaned (restart)
         └─ #166  api pool4, 2026-11-15 fast            partial — 756,215 rows   ◀ the reference run
run #174 (find/import, 2026-12-05)  the 20 repos whose #166 scans crashed (see 15, D-1), 20 rows, real ids
         └─ #175  api single token, 2026-11-15 fast     partial (1 repo gone) — 19 with signal, 17 with evidence of use
```

(Run ids, statuses and dates from the `runs` table; corpus rows from `corpora`.)

## 5.2 The import path (`serve/repo_import.py`)

`POST /detections/new` accepts a file upload and calls `parse_repo_file`. It is the only state-changing route with **no body cap** (commit `eb73b2d`, "uncapped repo imports and JSON export support", 2026-10-14): the same route accepts this app's own JSON run export, and a full-corpus export runs to tens of megabytes. `repos_rust.csv` itself is only 1.4 MB.

- **Format sniffing**: `.json` extension *or* a body starting with `{`/`[` → JSON; else CSV. JSON may be this app's own search export (an object with `items`) or a bare array of objects. Decoded as `utf-8-sig` (tolerates a BOM, e.g. from this app's exports or Excel).
- **CSV columns** (case-insensitive headers): the name from the first present of `full_name, repo, repository, name`; the id from `repo_id, id`; stars from `stargazers, stars`. Missing name column → "the CSV needs a full_name or repo column".
- **Row rules**: the name must be exactly `owner/repo` with both parts non-blank; duplicates (case-insensitive) are skipped; ints are parsed via `int(float(text))` and must be > 0. Skips are counted, not fatal; zero usable rows → "no usable rows found".
- **What is ignored**: every other column. `repos_rust.csv` carries `repo, stars, forks, commits, lang_bytes, url` — the import takes **only `repo` and `stars`**; `commits` and `lang_bytes` are dropped. So run #87's `run_items` have `commit_count` NULL for all 17,757 rows and no language; detection fills those from elsewhere (5.4).

`import_repos_as_run(engine, parsed, name)`, one transaction:

1. **Owners** (`_ensure_owners`): look up logins in batches of 5,000; create missing owners with **synthetic negative ids** (`min(existing min id − 1, −1)`, decreasing), type `User`, inserted in batches of 2,000.
2. **Repos** (`_ensure_repos`): look up full names; a repo already in `repos` (from an earlier live search) keeps its **real GitHub id**. A missing repo gets the file's `repo_id` if one was given and is free, else a synthetic negative id; rows are inserted with `node_id = "import:<owner>/<repo>"`, `visibility = "public"`, `stargazers = stars or 0`.
3. **Run**: `kind='find'`, `status='done'` immediately, `filter_spec = {"gitcorpus_filter": 1, "q": "import: <filename[:200]>", "import": {"rows": N, "skipped": K}}`, totals = N, `started_at = finished_at = now()`. Its `filter_hash` is the SHA-256 of that canonical spec — so **re-importing the same file with the same name produces the same hash** (runs #41 and #87 share the `import: repos_rust.csv` spec text).
4. **Run items**: `(run_id, repo_id, full_name, stargazers)` in batches of 2,000.

Run #87 today: 17,757 items, **72 with negative placeholder ids** (repos that were not in `repos` when imported — never hydrated, so they have no language or creation date), 2,596 whose `repos.default_branch` is NULL, minimum stars 4.

## 5.3 Placeholder ids downstream

- Detection scans placeholder rows normally; the API path addresses repos by `full_name`, so a negative id never reaches GitHub.
- `detection_evidence.repo_id → repos.id` is satisfied by the placeholder row.
- Exports map a negative id to the real id when any positive `run_items` row shares the full name ([09 §9.5](09-detection-persistence-and-exports.md)).
- Analysis cohorts by creation date **exclude** the 72 rows with no recorded creation date "instead of plotting them as an 'Unknown' cohort … all CSV-import placeholders with synthetic negative ids" (`docs/analysis-diagnostics-progress.md`).

## 5.4 What a detection inherits from an import

`orchestrator._candidates` reads every snapshot field as `COALESCE(run_items.x, repos.x)` ([07 §7.4](07-api-detection.md)). For run #87 that means the frozen snapshot supplies only name, id and stars; **language, creation date, pushed date, archived flag and licence come from the live `repos` mirror** as it stood when the detection started (for the 17,685 non-placeholder repos, as last refreshed by whichever live search hydrated them — chiefly run #9). Run #166's own snapshot afterwards has `language` for 17,685 rows (all `Rust`; the 72 placeholders NULL), `repo_created_at` for 17,685, and `commit_count` for **17,558** — filled from the API history query's live `totalCount` and written back into the run item (`_repo_document`), absent only for the 179 unreachable and 20 crashed repos. Median commits 249.5, median stars 11, max stars 195,208.

This is a deliberate trade: an import is cheap and reproducible, but its non-name fields are only as fresh as the mirror. A study that needs a frozen `ran_at` for every field should detect over a live Find's run, whose `run_items` carry the hydrated snapshot.

## 5.5 Corpora (`serve/corpora.py`)

A corpus is a **name for a finished find run** — `corpora(id, name UNIQUE, source_run_id → runs.id, note, repo_count, frozen_at)` — not a copy of its rows. `freeze_corpus` requires the run to be finished (`done`/`partial`), counts its `run_items`, and stores the count; `POST /runs/{id}/corpus` creates one, `POST /corpora/{id}/delete` removes it. The corpora page shows each corpus's latest detection. Detections reference `source_run_id`, never a corpus, so "deleting a corpus cannot orphan detection history" (ruling, 2026-10-14). Existing corpora: #2 "Rust — 2026-10-03" (500 repos, run #1), #3 a user-scoped test corpus (8), #4 "Rust Corpus 7th October 2026" (17,795, run #9), #5 "initial rust corpus collected on October 6 2026" (17,757, run #41). Run #87 has no corpus row; it was used directly.
