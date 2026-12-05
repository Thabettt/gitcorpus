# 09 — Persisting detection: evidence, facets, documents, the detail page, exports

[← index](README.md) · [← 08 Git & hybrid detection](08-git-hybrid-detection.md) · [10 Analysis →](10-analysis.md)

Both detection engines ([07](07-api-detection.md), [08](08-git-hybrid-detection.md)) end in the same four tables and the same export routes. This file covers what is written, in which transaction, how the detail page stays fast on a 756k-row run, and every export format with its exact schema.

Code: `detect/orchestrator.py` (API persistence, `stream_detections`), `detect/git_orchestrator.py::_persist_scan`, `serve/executor.py` (bundle, CSV cell rules, evidence CSV row), `serve/runs.py` (export dispatch and streamers), `serve/detect.py` (routes, detail page, evidence API). Docs: `docs/development-log.md` 2026-10-18 sections, `docs/superpowers/plans/2026-10-18-detection-exports-and-elapsed.md`.

---

## 9.1 What one finished repo writes, and when

Per repo, **as soon as its scan completes**, one transaction (`engine.begin()`):

1. `INSERT detection_evidence` — one row per deduped hit: `run_id, repo_id, pack_version, agent, channel, evidence, family_id, family_name, observed_as, variant, rule_id, rule_lifecycle, evidence_semantics, forge, role, confidence, provenance_ref, is_current, is_historical, metric_eligibility, explanatory_note` (`detected_at` defaults to `now()`).
2. `INSERT detection_repo_filters … ON CONFLICT DO NOTHING` — distinct `(agent, channel)` facets of **positive, non-`Generic`, current-presence-eligible** hits (`orchestrator._facets`).
3. `INSERT run_items … ON CONFLICT (run_id, repo_id) DO UPDATE` — the frozen corpus fields plus `detection = <repo document>`.
4. Git/hybrid only: `INSERT detection_checkpoints … ON CONFLICT DO UPDATE` with `clean` and the repo's `_SummaryContribution` — "Same transaction as the run item: a resume never sees a checkpoint whose evidence is missing, or the reverse."

At the end of the run, `execute_run` replaces **all** `run_items` of the run from the payload (`_snapshot_items`, batches of 1,000), writes the bundle, then the run row, then the analysis snapshot ([01 §1.3](01-runtime-substrate.md)). The per-repo upsert exists so pages show progress mid-run; the final replace makes `run_items` exactly the payload (for detect runs the two are identical).

Redaction contract (dev log 2026-10-14): no commit-author or committer **email** ever reaches `detection_evidence`, bundles, exports or audit rows. Identity hits store `{login, commit, field}`; v1 trailer snippets and `AGENTS.md` content snippets pass through redaction (`<email>`), and `redact_span` first widens any address an excerpt's edge cuts through ([15](15-known-defects.md) D-21); v2 trailer evidence stores the trailer value — for co-author rules this is an agent's product address (`noreply@anthropic.com`, `cursoragent@cursor.com`), and the stored row says which field matched. Enforced by tests across DB, bundle, export and audit. Checked against run #166 for this bundle: every `co_author_email` stored in its evidence is a product or bot address — `anthropic.com` (272,371 rows, 2 addresses), 17 GitHub-noreply bot identities such as `Copilot`, `devin-ai-integration[bot]`, `google-labs-jules[bot]`, `claude[bot]`, `github-advanced-security[bot]` (9,635 rows), `cursor.com` (7,309), `openai.com` (855), `ampcode.com` (669), and smaller agent domains (aider.chat, alibabacloud.com, opencode.ai, letta.com, ona.com, all-hands.dev, mistral.ai, coderabbit.ai, windsurf.ai …); no personal address appears, because v2 co-author rules only match agent identities.

## 9.2 Indexing a table that only grows

`detection_evidence` is append-only per run and huge (run #99: 3,816,399 rows; #166: 756,215; in the 2026-10-18 runs master report — a git-ignored local file, `docs/findings/2026-10-18-runs-master-report.md` — the relation measured 776.2 MiB: 610.0 MiB heap, 166.0 MiB indexes). Decisions:

- **Autovacuum on insert-only tables** (migration 0018): `autovacuum_vacuum_insert_scale_factor = 0.02`, `autovacuum_analyze_scale_factor = 0.02`. Without it "insert-only tables otherwise never get their visibility map set, which pushed the planner into seq scans."
- **Covering composite indexes** shaped like the queries (migration 0027, built `CONCURRENTLY`): `(run_id, agent, channel, repo_id)`, `(run_id, channel, repo_id)`, `(run_id, rule_lifecycle, repo_id)`, `(run_id, evidence_semantics, repo_id)`, partial `(run_id, repo_id) WHERE is_current IS TRUE` / `WHERE is_historical IS TRUE`; plus `(run_id, repo_id)`, `(run_id, family_id)`, `(run_id, rule_id)`, `(repo_id)` and the partial committed-file index `(run_id, repo_id) WHERE channel='file' AND COALESCE(evidence->>'source','tree') <> 'gitignore'` (0022, used by analysis to separate committed files from `.gitignore` mentions).
- **A derived facet table** (`detection_repo_filters`, 0018) instead of `SELECT DISTINCT` over evidence: run #99 had 71,400 facet rows vs 3.8M evidence rows, and filtered detail pages dropped **from 5–15 s to 0.2–0.6 s**. Run #166: 38,628 facets.
- **Skip scans** for distinct-value dropdowns (`serve/detect.py::_distinct_evidence_values`): a recursive CTE that walks the `(run_id, column, repo_id)` index one value at a time — `SELECT column … WHERE run_id=:run AND column > last ORDER BY column LIMIT 1` — "so the cost is one index probe per distinct value, independent of how much evidence the run holds". Whitelisted to `rule_lifecycle` and `evidence_semantics` (the only columns with a leading-`run_id` index of that shape; any other column raises).
- **Statement timeouts** on page reads: the detail page runs on the bounded engine (15 s, [01 §1.5](01-runtime-substrate.md)); a slow filter returns a 503 page, never a stuck pool.

## 9.3 The detection detail page (`/detections/{run_id}`)

- 25 repos per page (`DETECTION_REPOS_PAGE_SIZE`), at most 300 evidence rows rendered per repo (`DETECTION_REPO_EVIDENCE_CAP`), 15 runs per list page.
- **Server-side, run-wide filters** in the URL (`?signal=1&agent=…&channel=…&state=…&semantics=…&page=N`). This replaced an inline script that filtered only the 25 rows already on the page — the first defect run #99 exposed. Semantics:
  - `signal` (by design broader than the headline: *any* stored signal, `Generic` markers, review and adjacent families included; the coding-agent headline is `run_items.detection->'agents'` and the summary's `repos_with_signal`, [07 §7.8](07-api-detection.md)) = repos with ≥ 1 evidence row where `channel <> 'bot'` and `metric_eligibility.repository_presence` is true or absent (the "With any signal" card's definition);
  - `agent`, `channel`, `state` (`current` → `is_current`, `historical` → `is_historical`, anything else → `rule_lifecycle = state`), `semantics` compose with **AND**, and non-matching evidence is hidden inside each repo;
  - repo membership is `SELECT DISTINCT repo_id FROM detection_evidence WHERE run_id=:run AND …` joined to `run_items`, ordered `stargazers DESC NULLS LAST, repo_id` (the corpus order), with pagination counting the filtered set ("repos 1–25 of 3,027 (filtered)");
  - agent/channel dropdowns come from `detection_repo_filters` (the whole run's values, not the page's); lifecycle/semantics dropdowns from the skip scan.
- Header: status, `Time elapsed` (`_format_span`, `—` until started), estimate vs. progress, token-pool utilisation for pool4 runs (live from `result_summary.token_pool`), skipped channels and unavailable repos for git runs.
- **Exports are hidden while queued/running** ("Exports unlock when the run finishes."), and the routes enforce it ([9.5](#95-the-export-routes)).

## 9.4 The bundle on disk

`runs/<filter_hash>/<run_id>/` — for run #166, `runs/a3a3022e2fd5538de7a7526346121a569f061d094a17b4b56111de71e0c137a0/166/`:

| File | Bytes (#166) | Content |
|---|---:|---|
| `bundle.json` | 83,502,262 | `{filter, filter_hash, run_id, ran_at, code_version, api_version, total_count, fetched, incomplete, items[], field_stats, timings}` (`code_version` since PR #6, [01 §1.3](01-runtime-substrate.md); absent from #166's); for detect runs `items` are run-item snapshots with the `detection` document (every bundle holds snapshots, never raw upstream JSON: [15](15-known-defects.md) X-3); `field_stats = {points: {phase: {points, responses}}, token_pool}` |
| `corpus.csv` | 1,683,605 | `id, full_name, stargazers, pushed_at, archived, language, license_spdx, country_iso, geo_confidence, country` (UTF-8 with BOM) |
| `detections.csv` | 443,473,150 | the flat evidence schema below, streamed from the DB at completion time |

The bundle's `detections.csv` is a point-in-time artifact; **exports never serve it for detect runs** (9.5).

## 9.5 The export routes

`GET /runs/{run_id}/export?format=…&stack=…` → `serve/runs.py::export_run` → `StreamingResponse`. For **detect** runs:

- `queued`/`running` → `409 {"error":"run_not_ready","run_id","status"}` (`RunNotReadyError`). The mid-run export path that "used to produce a ~1M-row 'complete-looking' CSV is closed."
- Every format is **regenerated from the database** with a server-side cursor (`execution_options(stream_results=True)`) in `result.partitions(1000)` batches — "never `.all()`, and never a cached bundle file whose schema or completeness can go stale". Run #99 verification: 3,816,399 / 3,816,399 rows at ~8.2 MB peak traced memory.
- Header `X-Gitcorpus-Regenerated: true`.
- Filenames carry identity (rows don't repeat it): `gitcorpus-detect-{run_id}-{pack}-evidence.csv | -evidence.json | -repos.csv | .json | -comparison.csv`, the pack segment sanitised to `[A-Za-z0-9._-]` (≤ 40 chars). Run #166's evidence export is `gitcorpus-detect-166-2026-11-15-evidence.csv`.

| `format` | Shape | Rows (#166) |
|---|---|---:|
| `detections` | flat evidence CSV, 46 columns | 756,215 |
| `detections-json` | streamed JSON array, one object per evidence row (`[`, `,`, `]` across partitions; `ensure_ascii=False`; `[]` when empty) | 756,215 |
| `csv` | repo rollup CSV, 46 columns | 17,757 |
| `json` | repos with their `detection` documents | 17,757 |
| `comparison` | the "integrated" per-repo CSV for Compare stacks, 59 columns, optional `stack` label | 17,757 |

For **find** runs, `json`/`csv` stream the bundle file if present, else regenerate (and `/vsearch/runs/{hash}/export` is restricted to `json|csv`).

### CSV cell rules (all detect exports)

`serve/executor.py::_csv_cell`: `None → ""`, booleans → `true`/`false`, strings → `_single_line` (CRLF, CR, LF each → the literal two characters `\n`) then `_excel_safe`: a leading `=` or tab, or a leading `+`/`-` that is **not** a plain number (`_NUMERIC_TEXT`), gets an apostrophe prefix (CSV-injection guard; `-75` and `+1.5` stay numbers). Files start with a UTF-8 byte-order mark (U+FEFF, bytes `EF BB BF`) in the first chunk only, so Excel opens them without mojibake and the header is never repeated. Result: one physical line per record — verified on run #99 (1,001 sampled records over 1,001 physical lines, every record the expected field count, 81 CJK snippets round-tripping).

### Placeholder repo ids

CSV imports create repos with **negative** placeholder ids (`node_id = 'import:owner/name'`, [05](05-corpora-and-imports.md)). Every detect export resolves a negative id to `max(repo_id)` of positive `run_items` with the same `full_name` from any run (`_resolved_negative_ids`); unresolvable placeholders keep their value. In the 2026-10-18 live check 66 of 67 resolved; `malon64/floe` stayed negative because the repo was renamed upstream to `OpenLakeForge/floe` and no stored row links the names. Run #87 still contains **72** negative-id rows.

### The evidence schema (`EVIDENCE_CSV_HEADER`, 46 columns)

```
repo_id, full_name, agent, family_id, family_name, observed_as, variant, rule_id,
rule_lifecycle, evidence_semantics, channel, forge, role, confidence, provenance_ref,
is_current, is_historical,
repository_presence_eligible, current_presence_eligible, activity_eligible,
authorship_eligible, generated_code_eligible, current_ratio_eligible,
historical_attribution_eligible, explanatory_note, detected_at,
commit_sha, path, path_source, file_size, file_empty, file_generic, file_weight,
pr_number, branch_head, branch_match, label, issue_number, issue_role,
login, identity_field, snippet, propagated, country_iso, country, evidence_json
```

Flattening (`_FLAT_EVIDENCE_KEYS`): `commit→commit_sha, path, source→path_source, size→file_size, empty→file_empty, generic→file_generic, weight→file_weight, pr→pr_number, head→branch_head, match→branch_match, label, number→issue_number, role→issue_role, snippet, propagated`; `login` from `login` or `author`; `identity_field` from `field`; the seven eligibility booleans from `metric_eligibility`; `country_iso` = `COALESCE(run_item.country_iso, owner.country_iso)` and its name; raw evidence last as sorted-key JSON. `detected_at` is UTC ISO with `Z`. History of the schema: 25 columns (2026-10-18) → 23 (dropped per-row `run_id`/`pack_version`) → 46 (v2 rule contract + country).

### The repo rollup schema (`DETECT_REPO_CSV_HEADER`, 46 columns)

Corpus fields (`repo_id … country`), then `has_signal` (= non-empty `agents`), `unavailable`, `failure_class`, `adoption_level`, `commit_ratio`, `history_window_commits`, `history_eligible_commits`, `total_commits`, `history_coverage`, `history_complete`, `first_signal_at`, `agents` (pipe-joined), the lifecycle lists (`ever_observed`, `currently_configured`, `current_activity`, `historical_activity`, `authored_commits`, `review_participation`, `orchestration_only`, `legacy_markers`, `recovery_checkpoint`, `ambiguous_lineage`), and per-channel row counts computed in one grouped subquery: `evidence_rows`, `signal_rows` (non-bot, presence-eligible), `bot_rows`, `file_rows`, `content_rows`, `author_rows`, `branch_rows`, `label_rows`, `commit_trailer_rows`, `pr_metadata_rows`, `issue_rows`, `hidden_ref_rows`. Ordered by stars, like the page. On run #99 the export's 14,779 `has_signal` rows matched `result_summary.repos_with_signal` exactly.

### The comparison ("integrated") schema (`INTEGRATED_CSV_HEADER`, 59 columns)

Built for the Compare stacks page and the offline integrated datasets (`integrated_datasets/corpus_integrated_*.csv`, `scripts/build_integrated_csv.py`): `full_name, owner_login, stack, primary_language, stars, commits, authored_commits, commit_ratio, country, country_iso, geo_confidence, income_group, agentic_present, commit_adoption, adoption_level, agents_md_marker, agents_md_only, agents_found, current_agents, configured_agents, primary_agent, agent_count, current_agent_count, configured_agent_count, channels_count, channels_fired, evidence_count, evidence_semantics, has_*_evidence ×5, has_agents_md, review_participation_count, orchestration_only_count, legacy_markers_count, recovery_checkpoint_count, ambiguous_lineage_count, historical_only_count, authored_commits_by_agent, first_signal_at, created_at, oldest_scanned_commit_at, repo_created_at, pushed_at, first_signal_month, first_signal_days_ago, repo_age_days, age_at_adoption_days, days_since_push, is_active_last_90d, history_coverage, history_complete, is_archived, license_spdx, use_evidence_present, review_only, other_agents`. The offline builders (`build_integrated_csv.py`, `build_integrated_from_csvs.py`) write 60: they add `last_signal_at` after `oldest_scanned_commit_at`, always blank ("not available at per-repo granularity").

Derivations worth knowing (`_integrated_row_cells`):
- The last three columns, added in PR #6 (decision ledger 14.9), are `use_evidence_present`, `review_only` and `other_agents`:
  - `use_evidence_present`: the repo is in the headline's lower bound (non-empty `use_evidence_families`);
  - `review_only`: no coding-agent family, but an AI review agent;
  - `other_agents`: adjacent, watch and other non-agent families, pipe-joined.

  Each is blank when the document predates its field, as run #166 does. `scripts/build_integrated_csv.py` writes them the same way. `build_integrated_from_csvs.py` copies them only if its input CSV has them.
- `commit_adoption = "agentic"` iff `adoption_level ∈ {experimental, limited, consistent, pervasive}`; `agentic_present` iff the document's `agents` is non-empty; `agents_md_only` = a `Generic` marker and no named agent.
- `primary_agent` = the family with the most evidence rows in the repo, excluding `''`, `Generic`, `Rejected/noise`, ties broken by name; `authored_commits_by_agent` = JSON of `commit_trailer` row counts per family.
- `income_group` from `serve/data/country_wealth.json` via `serve/countries.py`.
- `is_active_last_90d` = pushed within 90 days of *export time* (`now`), so the column changes with the day you export.
- Sharp edges (catalogued in [15](15-known-defects.md)): the `agents_found` column is filled from `document.agents` (for v2 packs: families with *current* presence), not from `ever_observed`; `created_at` repeats `first_signal_at`; `oldest_scanned_commit_at` is always blank; `history_complete` prints `false` for unknown; and adjacent families (Serena, SpecKit, …) are counted in `agents_found`/`agent_count` — "count narrowly" is not applied there (2026-11-29 note).

## 9.6 The evidence API and pack API

- `GET /api/detections/{run_id}/evidence?limit=1..1000&offset&family_id&lifecycle&semantics&channel&forge&current&historical` → `{run_id, pack_version, total, limit, offset, items[]}`; `current`/`historical` use `IS NOT DISTINCT FROM` so `false` also matches; 404 for non-detect runs. Same rich contract as the CSV, typed by Pydantic models (`DetectionEvidenceResponse`) so it appears in the pinned OpenAPI schema ([12](12-quality-gates.md)).
- `GET /api/trace-packs` (summaries) and `GET /api/trace-packs/{version}` (full metadata).

## 9.7 Starting a detection (the form contract)

`POST /detections/from/{run_id}` (CSRF): builds a detect spec from the form — `pack_version`, `agents` (multi), `channels` (multi), `limit`, `source`, `clone_depth`, `clone_keep`, `scan_mode` — and **hard-codes `windows = {commits: 100, prs: 100, issues: 100}`**. The spec parser accepts 1–1,000 per window and the README describes them as adjustable, but no console control or JSON route sets them today; only the clone depth (1–5,000) is adjustable from the form. Validation order, each failure re-rendering the options page with a 400 and a hint: spec errors → token-mode error for API runs ("Choose the matching API token mode under System → Limits…") → source run must be a `find` run in `done`/`partial` → must have saved results → pack must exist → agents ⊆ pack roster (and **the whole roster is stored as `null`**, which "keeps the run identical to an unfiltered scan") → channels ⊆ `pack.channels()`. Then `create_run(kind="detect", source_run_id=…)`, submit, `303` to `/detections/{id}`.

`POST /detections/new` either takes an uploaded repo list (CSV/JSON, no body cap), creates an import "find" run and redirects to its options page — a new run on every upload, even of the same file ([05](05-corpora-and-imports.md)) — or takes the id of a finished search and redirects to the same options page. Corpora are an entry point resolved through `corpora.source_run_id`, "never an FK target — deleting a corpus cannot orphan detection history" (dev log ruling, 2026-10-14).
