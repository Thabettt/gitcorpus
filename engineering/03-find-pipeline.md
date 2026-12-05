# 03 — The Find pipeline: filter-spec → discovery → hydration → virtual filters → bundle

[← index](README.md) · [← 02 GitHub transport](02-github-transport.md) · [04 Geo resolution →](04-geo-resolution.md)

A **Find** (`kind = 'find'` run) is one live measurement of GitHub. Corpus #87 was not produced by a Find — it was imported ([05](05-corpora-and-imports.md)) — but its population was produced by live search run #9, and every concept here (immutable ids, lean vs hydrated rows, the funnel, warnings-as-partial) shapes what a detection inherits. This file walks the runner stage by stage.

Code: `serve/filter_spec.py`, `lib/qualify.py`, `serve/virtual_params.py`, `serve/runner.py` (`_run_filter`), `discover/graphql_search.py`, `discover/pipeline.py`, `scheduler/shard_planner.py`, `scheduler/state_machine.py`, `scheduler/tiering.py`, `hydrate/graphql_repo.py`, `hydrate/repo_client.py`, `hydrate/tail.py`, `store/upserts.py`, `store/lifecycle.py`, `enrich/cost_planner.py`, `enrich/segment_executor.py`, `enrich/trees_first.py`, `enrich/graphql_file_presence.py`, `enrich/graphql_owner_location.py`. Docs: `design/spec.md`, `design/how-the-data-flows.md`, `design/contracts/search-api.md`, `design/corpus-building-efficient-engineering.md`, `findings/01–06`, `docs/superpowers/specs/2026-10-08-graphql-discovery-design.md`, `design/loc-dilemma.md`.

---

## 3.1 Stage 0 — The filter-spec v1 document (`serve/filter_spec.py`)

```json
{"gitcorpus_filter": 1, "q": "...", "sort": "...", "order": "...",
 "virtual": {...}, "page": {"per_page": 20, "max_pages": 3}, "frame": {...}, "as_of": "..."}
```

- **Allowed top-level keys**: `gitcorpus_filter, q, sort, order, virtual, page, frame, as_of`. Anything containing `token` or `authorization` (case-insensitive) is rejected: "filter-spec files … never tokens or local state" — the file is meant to travel between machines and be shared.
- `sort ∈ {stars, forks, help-wanted-issues, updated}`; `order ∈ {desc, asc}` (ignored without `sort`).
- `page.per_page` 1–100 (default **20**), `page.max_pages` 1–10 (default **3**). (README examples show 100/10; those are explicit values, not defaults.)
- `frame` is recorded verbatim ("opaque corpus-frame config … for study designs", ruling R41); `as_of` must be an ISO-8601 date or datetime and is recorded, not enforced.
- Errors are collected (never fail-on-first) and every error carries a hint.
- **Identity**: `spec_to_dict` normalises (whitespace-collapsed `q`, explicit `page`, optional keys only when set) and `spec_hash = sha256(json.dumps(normalized, sort_keys=True, separators=(",", ":")))`. The run row's `filter_hash` uses the same canonical JSON of the stored spec ([01 §1.3](01-runtime-substrate.md)).
- `describe_spec` renders the plain-English sentence the console shows (run #9's spec reads "created since 2025-02-24 · Rust · 4+ stars · at least 50 commits · at least 175000 language bytes" — query tokens first, then virtuals), stating `country match: <tier>` only for an explicit non-default `min_geo_confidence` (ruling P15).

## 3.2 Stage 1 — Validation before any call (`lib/qualify.py`)

GitHub answers a typo'd qualifier (`updated:>2024`) with `200 OK` and treats it as search text — "wrong data and no error". So the whole query is tokenised (`"quoted phrases"` or whitespace tokens) and checked:

- **Allowlist** (`ALLOWED_QUALIFIERS`): `in, repo, user, org, size, followers, forks, stars, created, pushed, language, topic, topics, license, is, mirror, template, archived, good-first-issues, help-wanted-issues, has, props, fork, deployable, deployed` (from `findings/06-exhaustive-parameters.md`).
- **Typo hints** (`TYPO_HINTS`): `updated` → "use `pushed:` + sort=updated"; `push` → `pushed:`; `is:archive` → `archived:true`; `is:fork(s)` → `fork:true`; `is:sponsor` → `is:sponsorable`; `has:funding` → `has:funding-file`; `is:mirror` → `mirror:`; `is:template` → `template:`.
- `props.<NAME>:<VALUE>` requires **exactly one non-excluded `org:`** scope (ruling R11: `-org:` exclusions don't count); bare `props` is invalid.
- Limits: ≤ 256 keyword characters (`KEYWORD_LIMIT`), ≤ 5 explicit `AND/OR/NOT` (`OPERATOR_LIMIT`) — GitHub's documented search limits.
- **The delta test** (`delta_narrows`): a live test proves that adding a filter actually narrows results (`language:python` 34,207,993 → `+stars:>1000` 11,756), so "a silent `200` can never masquerade as filtering" (dev log, 2026-10-01).

## 3.3 Virtual filters (`serve/virtual_params.py`)

| Filter | Kind | Translated to `q`? | Enforced |
|---|---|---|---|
| `min_stars` | int ≥ 0 | yes: `stars:>=N` | also re-checked on the record |
| `team_topic` | `^[a-z0-9][a-z0-9-]{0,49}$` | yes: `topic:x` | record |
| `has_dockerfile` | bool | no | GraphQL file presence → trees fallback |
| `owner_country` | ISO 3166-1 alpha-2 in `KNOWN_ISO_CODES` | no | geo resolver at/above confidence |
| `min_geo_confidence` | `exact-iso > name > region > gazetteer-city > geocoder > weak`, default `gazetteer-city` | no | floor for `owner_country` |
| `min_commits` / `max_commits` | int ≥ 0 | no | hydrated `defaultBranchRef.target.history.totalCount` |
| `min_language_bytes` / `max_language_bytes` | int ≥ 0 | no | primary-language bytes from the hydration query |
| `min_loc` / `max_loc` | int ≥ 0 | no | **recorded only** — ruling R44: any use adds "`min_loc` is recorded but unenforceable in this run; results are incomplete" and the run is partial (`design/loc-dilemma.md` explains why LOC can't be had without cloning) |

`GET /vsearch/repos` takes virtuals as query parameters; unknown parameters get a 400 with a `difflib` hint.

## 3.4 Stage 2 — Count, plan, fetch (GraphQL discovery)

The 2026-10-08 rewrite moved discovery off the REST search meter (30/min) onto GraphQL points (`docs/superpowers/specs/2026-10-08-graphql-discovery-design.md`). Three steps:

**Count** (`count_total` → `count_queries`): `search(first: 1, query: q, type: REPOSITORY) { repositoryCount }`. Batched: up to `MAX_ALIASES = 20` aliased searches per query (`s0 … s19`), 1 point per query. Missing aliases are retried (max attempts, bounded sleep) only if the error text is transient.

**Plan** (`scheduler/shard_planner.plan_shards`):

- `target = min(1000, max(1, per_page × max_pages))` — **but the runner never passes `per_page`** (`serve/runner.py:934` passes only `max_pages`), so `per_page` defaults to 100 and the effective target is `min(1000, 100 × max_pages)`: 300 with the default `max_pages = 3`. (Docs describing the target as "`page.per_page × max_pages`" are describing the function signature, not the runner.) If `total_count > max_shards × target` the target jumps to 1,000 "so the plan can still fit `max_shards`".
- A window is fetchable when `count < target` (strictly) and `count ≤ scan_target (4000)`.
- **The user's own `created:` window is the root**: `split_created(query)` extracts every `created:` token (`>=D`, `>D`, `<=D`, `<D`, exact `D`, `D1..D2`, `D..*`, `*..D`, datetimes → date part; an empty range raises), `_merge_windows` intersects them, and only a dateless query falls back to `2008-01-01 → today`. Children are built by `replace_created` — **replace the token, never append** — because GitHub treats duplicate same-type qualifiers as a **union**; the original append-based planner made every shard ask the same question, never converged, walked single days from 2008, and returned repos outside the user's window (fixed `d04bc34`, 2026-10-06).
- Level-batched bisection: up to `batch_size (20) × probe_concurrency (min(discovery_concurrency, 8))` windows probed per level in parallel; zero-count windows dropped; fetchable windows become leaves; a window that is still over target at a **single day** becomes an `oversized` leaf — "still fetched and flagged incomplete rather than dropped".
- `plan_capped` when leaves reach `max_shards` with work pending; leaves sorted by date and truncated.
- Measured (run-#9 filter, `language:rust stars:>=4 created:>=2025-02-24`, 2026-10-08 spike): 111 probes in 9 batched queries → 56 shards in 8.9 s.

**Fetch** (`discover/pipeline.run_search_discovery`): shards are persisted (`shards` rows, `ShardStore`), then a `ThreadPoolExecutor(discovery_concurrency = 32)` runs `_Worker.process(shard_id)` with the limiter temporarily raised to 32 slots (`bound_concurrency`, [02 §2.7](02-github-transport.md)).

- Each page: `search(first: 100, after: cursor, query, type: REPOSITORY) { repositoryCount pageInfo { hasNextPage endCursor } nodes { ... on Repository { … } } } rateLimit { cost remaining }`. **Lean node fields** only: `databaseId, id, nameWithOwner, name, owner{login __typename …databaseId location websiteUrl}, stargazerCount, forkCount, isArchived, isFork, visibility, primaryLanguage, licenseInfo, pushedAt, createdAt`. The relevance `score` is never stored ("relevance relative to that one query, meaningless to store or sort by later").
- **Adaptive page halving**: a 499/502/504 halves the page size (100 → 50 → 25, `MIN_PAGE_SIZE = 25`) and retries; at 25 it gives up for that shard.
- Budget per shard = `max_pages × 100` results; a shard that still `hasNextPage` when the budget runs out is **page-capped** (incomplete, counted). A shard whose `repositoryCount > fetched` with no next page is also incomplete.
- Pages are buffered and upserted every 10 pages or 1,000 items (`_UPSERT_EVERY_PAGES/ITEMS`) — the lean rows land in `repos`/`owners` immediately. Shards flush in parallel, and one owner can own repos in several date shards, so owner upserts are serialised (3.6).
- Shard states: `pending → active → done | incomplete`. Errors (`RequestFailed`, `ThrottledError`, `PartialResultsError`, `MalformedResponse`, `httpx.HTTPError`) mark the shard `incomplete` and the run continues; `RunCancelled` or `DeadlineExceededError` flush what was buffered and put the shard back to `pending` (resumable).
- Measured: 418 pages, 32 in flight → **38,969 unique ids in 59.0 s; 67.9 s total; ~430–500 points; 0 retries** (spike); live validation on the default path: 192 shards, 39,007 ids in 109.3 s, 0/192 incomplete.

**Accepted cost (discovery spec §3)**: discovery upserts rewrite the full repo row from the lean fields, so a run with `max_hydrate < max_candidates` can replace previously hydrated detail for repos outside the hydrate window.

## 3.5 Stage 3 — Candidates and hydration

- **Candidates**: `_ordered_rows` loads the discovered ids from the DB (in 5,000-id batches), skips tombstoned rows, and orders with `scheduler/tiering.order_repos`: **stars descending, then `pushed_at` descending** (two stable sorts). Then `max_candidates` and `max_hydrate` truncate, each truncation adding a warning.
- **Hydration** (`hydrate/tail.refresh_repos_batched`): the `RepoDetailsAdapter` query asks per alias for `databaseId, id, name, nameWithOwner, stargazerCount, forkCount, watchers{totalCount}, issues(states:[OPEN]){totalCount}, diskUsage, isArchived, isDisabled, isFork, isTemplate, visibility, description, homepageUrl, pushedAt, updatedAt, createdAt, defaultBranchRef{name target{… history(first:1){totalCount}}}, primaryLanguage{name}, languages(first:10){edges{size node{name}}}, licenseInfo{spdxId}, repositoryTopics(first:100), has*Enabled ×5, parent{nameWithOwner}, owner{login __typename … databaseId location websiteUrl}` — so commit counts and language bytes cost **no extra calls**. `RepoDetails.payload` is REST-shaped "so `upsert_repos` is reused unchanged".
- Concurrency `min(limiter_max_concurrent, HYDRATION_CONCURRENCY_CEILING = 32)`; batch size from settings (29 default).
- **Fetch and apply overlap**: resolved repos are buffered into chunks of `_APPLY_BATCH = 500` and handed to a dedicated `hydrate-apply` thread through a bounded queue (`_APPLY_QUEUE_DEPTH = 20`); the consumer runs `apply_hydration_batch`. This retired the "per-repo DB writes are the slow tail" residual (run #9 had spent ~25 min in hydrate+filter). Progress phases `hydrating` (fetch) and `saving` (apply).
- **REST fallback per repo** (`hydrate_repo`): `GET /repos/{full_name}` with `If-None-Match` from the stored ETag → `304` counts as `not_modified` (free); `404` → `apply_hydration(not_found=True)` **tombstones** the repo (`deleted_at`) and returns "handled"; `301/302/303/307/308` are followed (renames); `401` escalates to `GraphQLAuthError`; then a separate commit-count call (`Link: rel=last` trick) keyed by the **candidate key**, not the hydrated id ("a rename hazard", fixed 2026-10-06).
- Stats (`RefreshStats`): `refreshed, not_modified, tombstoned, renamed, failed, fallbacks, unresolved{name: reason}, commit_counts, language_bytes, fetch_seconds, apply_seconds, batch{…}`.

## 3.6 Storage discipline (`store/upserts.py`, `store/lifecycle.py`)

- **Immutable id is the key.** `repos.id` / `owners.id` are GitHub's `databaseId`s; `full_name` is `citext UNIQUE` and *mutable*.
- `normalize_repo` coerces counts (`_coerce_count` tolerates junk; a JSON `Infinity`/`1e400` raising `OverflowError` is a known residual), timestamps, booleans; invalid items are counted as `skipped` (→ warning "N search result(s) could not be saved").
- `dedupe_items` before every write; batches of 500; one transaction per batch: owners first (`_upsert_owners`), then **name-collision repair**, then insert/update/unchanged classification by field comparison (`_changed`, including ETag), then `INSERT … ON CONFLICT (id) DO UPDATE`.
- **Name-collision repair** (`_rename_stale_full_names`): if a row's `full_name` is currently held by a *different* id (a repo was renamed away and another took the name, or two repos swapped names), the holder is renamed to `<name>~<holder_id>` to free the unique constraint, and its old name goes to `full_name_history`. History rows are written for every insert and every observed rename (`ON CONFLICT DO NOTHING` on `(repo_id, full_name)`; ruling R22 "bootstrap inserts first-insert history").
- **Owner upserts run one at a time.** `_upsert_owners` reads which owners exist, then inserts the rest with `ON CONFLICT (id)`; two parallel discovery flushes could both see a new owner as absent, and the second insert then failed on the non-arbiter `owners_login_key` index, ending the run. It now takes `pg_advisory_xact_lock(_OWNERS_LOCK)` first, held until the batch's transaction commits ([15](15-known-defects.md) R-3, `dc2804e`).
- Tombstones are never deleted by a run; `purge_tombstones` exists for retention policy (`docs/legal-gates.md`).
- A COPY-based bulk path (`bootstrap_copy`, TEXT COPY because "PG18 forbids binary `ON_ERROR`", ruling R23) exists but is quarantined as unused.

## 3.7 Stages 4–6 — Virtual filters and enrichment, cheapest first

**Cost plan** (`enrich/cost_planner.plan_enrichment`): `FIELD_COSTS` — record (0): `min_stars`, `team_topic`; mirror (1): `owner_country`, `min_geo_confidence`; single (2): `has_dockerfile`, `min/max_commits`, `min/max_language_bytes`; batched (3): `funding`, `discussions`, `sponsors`; deep (4): `coverage`, `ci`, `loc`, `min/max_loc`. At the default `page` depth, priorities > 2 are dropped from the plan. Steps are sorted by priority, so a repo that fails a cheap check never spends calls on an expensive one.

**Execution** (`enrich/segment_executor.execute_segments`): candidates ranked survivors-first (`order_repos`), split into id-range segments (the runner always uses **one** segment — multi-segment parallelism is "built but not wired"), each handler applied in plan order to the shrinking survivor set; `SegmentStats.per_field_sources`, `calls_spent`, `requeues`, `warnings` become the bundle's `field_stats` (the funnel). Budget: `max_enrich` checks across all handlers.

- **Owner geo first**, from stored data only (`_resolve_owner_geo(fetch_missing=False)`), then the `owner_country` handler may fetch missing owner locations in GraphQL batches ([04](04-geo-resolution.md)).
- **Commits / language bytes** read what hydration returned; unknown → skipped with a warning.
- **`has_dockerfile`** (`_apply_dockerfile`): GraphQL `FilePresenceAdapter("Dockerfile")` batch first; fallback `fetch_tree` (recursive, root listing merged when truncated). "A truncated tree cannot prove absence; treat it as unknown so the repo is skipped-and-warned instead of silently filtered out." One tree call answers every path question — never N `contents` calls.

## 3.8 Stage 7–9 — Sort, payload, honesty, bundle

- `apply_sort`: `stars` (default), `forks`, `updated` (= `pushed_at`), each with `pushed_at` then `id` tie-breakers; `help-wanted-issues` has no local data → order kept + a warning.
- **Every truncation is a warning, and any warning makes the run `partial`** (`incomplete = bool(warnings) or …`, `runner.py:1113`). The warning catalogue: incomplete shards; deadline during discovery; page-capped shards; plan capped at `max_shards`; unsavable results; "collected N unique repos of ~total"; discovered-but-missing-locally; dropped by `max_candidates`; not hydrated due to `max_hydrate`; unresolved hydration (with three sample reasons); deferred by point reserve or secondary budget; tombstoned; unwired full-depth fields; geo/Dockerfile/commit/language-bytes skips; `help-wanted-issues` sort; R44 LOC warnings. Warnings live in the payload and bundle only, not in a DB column (a recorded residual).
- `field_stats` = segment stats + `geo_resolver_version` + `points` (per phase) + `graphql` (hydration/files/owners `BatchStats`); `timings` = `count, discovery, candidates, hydration, hydration_fetch, hydration_apply, enrich, sort_payload, snapshot`.
- The executor writes `run_items` + `bundle.json` + `corpus.csv` ([01 §1.3](01-runtime-substrate.md)). Replay (`GET /vsearch/runs/{hash}`), export, diff (`/runs/{id}/diff?against=`, new/gone/changed by id) and the per-run quality report (`serve/quality.py`: count parity, duplicates, null ratios with a 0.5 warn threshold, incompleteness, bundle readability, field coverage) all read the frozen snapshot, never GitHub.

## 3.9 The reference measurement behind corpus #87: run #9

Filter `created:>=2025-02-24 language:rust` + `min_stars 4, min_commits 50, min_language_bytes 175000` (dev log, 2026-10-06/07):

- 38,833 repos found (`total_count`, drifting 38,820 → 38,823 → 38,833 over ~5 h).
- Hydration: 1,942 GraphQL requests, 38,833 values, 0 fallbacks, 0 unresolved; ~2,800 repos/min at concurrency 10 (was ~300–400 sequential).
- Funnel (`field_stats`): 38,833 → 21,503 (`min_commits`) → **17,795 exported** (`min_language_bytes`); 0 skipped; 0 incomplete shards; status `done`; 78 min for the resumed attempt.
- The comparison with `repos_rust.csv` (**17,757 rows**, the file later imported as run #87) showed a net difference of 38 — 49 added / 11 removed, 0 deleted, 1 rename pair, several 4-star boundary repos — explained by GitHub's unstable search pagination and boundary drift, not by a pipeline bug (`design/methodology.md` B-8).

## 3.10 Quarantined discovery modes

- `GET /repositories?since=` cursor scan (`discover/since_scan.py`, `run_since_scan`) and org/user enumeration (`discover/org_enum.py`, `run_org_enum`) are implemented and tested (core REST meter, no 1,000 cap) but not reachable from any route. `tests/quarantine_manifest.txt` lists the since-scan runner (with `purge_tombstones` and `bootstrap_copy`) so its tests must keep running; org enumeration is simply unrouted, with its own unit tests ([12 §12.3](12-quality-gates.md)).
- Ruling R58 (2026-10-02) superseded the earlier "preserve unwired code" policy: "dead code is a trap; deleted work is recoverable from git". Deleted under it that day: `RetryQueue`, `order_shards`, `plan_id_ranges`, the zero-auth mirrors, an earlier `graphql_batch`, `fetch_metafiles`, `skeleton.py`; and on 2026-10-08, when GraphQL discovery replaced REST paging, the Redis Streams shard queue with its `retry_or_dlq`/`reclaim_stale`/PEL machinery.
