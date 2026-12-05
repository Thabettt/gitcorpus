# 01 — Runtime substrate: process, web app, executor, database

[← index](README.md) · [← 00 Orientation](00-orientation.md) · [02 GitHub transport →](02-github-transport.md)

## 1.1 Process start: `python -m serve` (`serve/__main__.py`)

`main()` does four things, in this order, and the order is the decision:

1. **`refresh_windows_user_credentials()`** (`__main__.py:6`). On Windows only, it opens `HKEY_CURRENT_USER\Environment` and fills `GITHUB_TOKENS` / `GITHUB_TOKEN` *only if they are missing or blank* in the process environment, expanding `%VAR%` references. Why: Windows processes inherit a snapshot of their parent's environment, so a server restarted from a terminal opened before `setx` would keep using stale (or no) credentials. Explicit process variables still win. Every `OSError` is swallowed — a missing key must not stop the server.
2. **`contain_process_tree()`** (`lib/procguard.py:49`). Creates a Windows Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (`0x2000`), assigns the current process to it, and **holds the handle in a module global for the process lifetime**. Every child spawned afterwards (every `git clone`, `git cat-file --batch`, `git rev-list`) inherits the job; when the server dies — cleanly, by `Stop-Process`, or by crash — the kernel closes the handle and kills the whole tree. Why: git detection runs dozens of long-lived `git cat-file --batch` children at once; without containment a killed server would leave them running against the clone directories. It landed on 2026-10-18 (`e567b6d`), the day of git run #99, whose analysis records "0 orphans (job-object containment active)". Returns `False` (no-op) on non-Windows or if the OS refuses; idempotent via the `_handle` guard.
3. **`recover_orphaned_runs(engine)`** (`serve/executor.py:644`) — only if `DATABASE_URL` is set. One `UPDATE runs SET status='failed', error='orphaned: process restarted', finished_at=now(), progress_*=NULL WHERE status IN ('queued','running')`. A throwaway engine is created and disposed. Why: the executor is in-process; if the process died, any run that claims to be queued or running is a lie. Marking them `failed` (not deleting) keeps them resumable. **Run #166's history shows this in action:** runs #164 and #165 (the two attempts immediately before it, same corpus, same pack) both carry `error = "orphaned: process restarted"` — the server was restarted under them on 2026-11-15 at 12:37 and 15:35, and #166 was the next clean start three minutes later.
4. **`uvicorn.run("serve.app:app", host=GITCORPUS_HOST or 127.0.0.1, port=GITCORPUS_PORT or 8000)`**. Localhost binding by default is a security decision (the console has no authentication; `README` "Being a good citizen").

Note the import order inside `main()`: `uvicorn`, `procguard` and SQLAlchemy are imported *after* the credential refresh, and `serve.app` is imported by Uvicorn by string, so the module-level `app = create_app()` (`serve/app.py:1155`) runs with the refreshed environment.

## 1.2 The application factory (`serve/app.py:348 create_app`)

`create_app` takes every external dependency as an injectable keyword: `engine`, `runner_factory`, `detect_runner_factory`, `runs_root`, `clone_root`, `clock`, `redis_ping`, `token_present`, `token_count`, `token_source_name`, `metrics_redis`, `find_count_factory`, `clone_disk_free`. Production passes none of them; tests and the golden harness pass all of them so that every page renders deterministically (`build_golden_app` injects `metrics_redis=lambda: None`, a fixed clock, and a fixed `clone_disk_free`).

**Middleware stack** (added in this order, so Starlette executes them in reverse — `BodyLimit` outermost, then `TrustedHost`, then `OriginCsrf`; the CSRF-cookie issuer that `register_pages` adds later with `@app.middleware("http")` wraps all of them, [11 §11.3](11-console.md)):

| Middleware | Rule | Why |
|---|---|---|
| `BodyLimitMiddleware` (`serve/middleware.py:62`) | For `POST/PUT/PATCH/DELETE` only. Default cap `JSON_BODY_LIMIT_BYTES = 1 MiB`; `/find` gets `UPLOAD_BODY_LIMIT_BYTES = 10 MiB` (filter-spec uploads); `/detections/new` gets `UNLIMITED_BODY_LIMIT = 0` (it also accepts this app's own JSON run exports, which reach tens of MB; [05 §5.2](05-corpora-and-imports.md)). Rejects early on a declared `Content-Length` over the cap, then *also* counts streamed bytes (a lying or absent `Content-Length` cannot bypass it). On rejection: `413 {"error":"payload_too_large","limit":N}`. The accepted body is buffered and replayed to the app. | Adversarial-hardening Phase 2: an unbounded body is a trivial memory DoS on a single-process server. |
| `TrustedHostMiddleware` | `allowed_hosts = ["localhost","127.0.0.1","[::1]"] + GITCORPUS_ALLOWED_HOSTS` (`app.py:88`), `www_redirect=False`. | DNS-rebinding defence for a no-auth localhost console. |
| `OriginCsrfMiddleware` (`serve/middleware.py:33`) | For state-changing methods: if an `Origin` (or, failing that, `Referer`) header is present and is not same-origin (scheme, hostname and effective port all equal the request's `base_url`), answer `403 cross-origin request rejected`. Requests carrying neither header pass (script clients). | Defence in depth; the per-route CSRF token (`pages.validate_csrf`) is the second layer. |

**Two engines, one lazily-built set of singletons.** `_LazyLoaders` (`app.py:323`) is a double-checked-locking cache: a global lock protects a dict of per-key gate locks, so two concurrent first requests construct the engine (or runner, or executor) exactly once. This was a real bug — regression test `tests/unit/test_app_singletons.py::test_lazy_loader_constructs_once_under_concurrency` (fixed in `def016b`). The keys:

- `engine` — page/API traffic.
- `background_engine` — **a separate SQLAlchemy engine (and therefore a separate connection pool) for find/detect runs** (`app.py:398`). Why: a slow page plus a polling tab could take every pooled connection and stall a running scan's evidence writes, and a scan could starve pages. When a caller injects an engine (tests), the same engine is shared.
- `runner` — the find runner closure: on each run it reloads `RunSettings`, builds `deps` with `max_concurrent=settings.limiter_max_concurrent`, calls `run_filter(deps, parse_filter_spec(spec), config=runner_config_from(settings), run_id=...)` and always closes the `httpx` client in `finally`.
- `detect_runner` — `serve.detect.build_detect_runner(background_engine)`.
- `executor` — one `RunExecutor` over the background engine.

## 1.3 The run executor: one thread, one queue (`serve/executor.py:695`)

Ruling R30: "Single-worker in-process run executor (no Redis queue for runs)". The whole system runs **at most one job at a time**.

- `queue.PriorityQueue` of `(priority, sequence, job, future)`. **Priority 0** is `submit_call` — synchronous API work (`GET /vsearch/repos` cache misses run through it so they respect the same serialization and deadline). **Priority 1** is `submit(run_id)` — a whole find or detect run. `itertools.count()` breaks ties FIFO. Consequence (README "Known operational constraints"): *a run occupies the executor for its whole duration*; an API search issued during a 5-hour detection waits behind it (its priority only helps against *queued* runs, not the running one).
- One daemon thread `_work` pulls forever; results/exceptions go into a `concurrent.futures.Future`.
- `_futures` is pruned of done futures on every `submit` (parked residual "executor future eviction", fixed).
- Cancellation is a `threading.Event` per run id, stored in `_cancel_events`. `request_cancel` sets it (creating it if the run hasn't been submitted yet). `submit` reuses an already-set event so a Stop that raced ahead of the submit still wins.
- `wait_for(run_id, timeout)` and `wait(timeout)` exist for API routes and tests; `wait` returns true only when idle *and* `unfinished_tasks == 0`.

**`execute_run`** (`executor.py:519`) is the lifecycle of every run, find or detect:

1. Load the row. If the cancel event is already set, write `status='cancelled'` and return without running (a queued run stopped before it started).
2. `UPDATE status='running', started_at=now(), progress_phase='starting', progress_done=0`.
3. Bind two **contextvars** for the duration: `lib.cancellation` (bound to `cancel.is_set`) and `lib.progress` (bound to `ProgressReporter.update`). This is why deep code (planner loops, GraphQL chunks, per-repo detection loops) can call `cancellation.check()` and `progress.report(...)` without any parameter threading. Worker threads copy the context (`contextvars.copy_context()`) when they need these ([07 §7.4](07-api-detection.md)).
4. Call the runner → `RunPayload`. Check cancellation once more.
5. **Snapshot**: `_snapshot_items` deletes the run's `run_items` and re-inserts all of them in batches of `_SNAPSHOT_BATCH = 1000`, reporting phase `writing` (shown as "Saving results"). For run #166 that is 17,757 rows in 18 batches, 8.02 s (`bundle.json → timings.snapshot`). (The run-#99 analysis notes this delete-and-reinsert as a deliberate cost: `docs/findings/2026-10-18-run99-detection-analysis.md` line 37.)
6. **Bundle**: `_write_bundle` writes `runs/<filter_hash>/<run_id>/bundle.json` (`json.dump(..., ensure_ascii=False, indent=2)` — streamed to the file, not built as one string), `corpus.csv`, and, for detections, `detections.csv` either from `payload.detections` (list) or `payload.detections_source()` (a callable that streams evidence back out of the database — the API and git orchestrators both use the callable so a 750k-row run never materialises in memory). For #166: `bundle.json` 83,502,262 bytes, `corpus.csv` 1,683,605 bytes, `detections.csv` 443,473,150 bytes, under `runs/a3a3022e…c137a0/166/`.
   The bundle also carries `code_version` (below).
7. `UPDATE status = 'partial' if payload.incomplete else 'done'`, counters, `incomplete_shards = 1 if incomplete else 0` (a boolean stored in an integer column — for detect runs it means "something was partial", not "a shard"), `bundle_dir`, `result_summary`, `finished_at`, clear progress.
8. For detect runs only: `refresh_analysis_snapshot(engine, run_id)` inside its own `try/except Exception` that only logs. Ruling in the comment: the snapshot "is a rebuildable read optimization. Never turn a valid detection into a failed run when its projection fails."
9. `RunCancelled` → `status='cancelled'` (rendered "Stopped", resumable). Any other exception → `status='failed'`, `error=_error_message(exc)`.

**`code_version()`** (`executor.py:397`, roadmap R10, PR #6): the gitcorpus commit the process runs, as `{commit, dirty}`. `dirty` is true when `git status --porcelain` shows changes under `src`, `scripts` or `packs` (untracked files included; `packs/validation`, where labelling sheets are written, excluded), so a result can't silently claim a clean version. It is taken once at import (`_CODE_VERSION_AT_IMPORT`), so a checkout made while the server runs can't relabel the running code; `GITCORPUS_CODE_VERSION` pins it for installs without a git checkout (then `dirty` is `null`); a failing `git` gives `{commit: null, dirty: null}`. Every bundle records it, and so does every run's `result_summary` when there is one (detect runs; find runs have none, so theirs is in the bundle only). Runs before PR #6, run #166 included, have no record; run #175 records `e5f977e`, clean.

**`_error_message`** (`executor.py:93`): `"{Type}: {exc}"`, first line only, then truncated at the first of `{`, `Validation Failed`, `upstream` (if found after position 0), capped at 300 chars. Why: GitHub error bodies are JSON and can echo request content; run errors are shown in the console, so raw upstream bodies must never leak into them (parked residual, closed 2026-10-02).

**`ProgressReporter`** (`executor.py:478`): throttled to one DB write per `min_interval = 1.0 s` *unless* the phase changed (immediate) or `force=True`. A phase change also stamps `progress_started_at`, which is what makes the console's ETA phase-relative. Counter keys `total_count, fetched, updated, unchanged, skipped` are written through when present.

**`reset_run_artifacts(engine, run_id, keep_finished=False)`** (`executor.py:665`): before a resume. Every table is guarded with `to_regclass(...)` so the function works on a database migrated to any revision. With `keep_finished=True` (detection resume), every delete gets `AND repo_id NOT IN (SELECT repo_id FROM detection_checkpoints WHERE run_id=:run_id AND clean)`, so only repos with a *clean* checkpoint survive; `analysis_snapshots` is always deleted. Run #166 has 0 checkpoint rows — API detection does not checkpoint (README: "Mid-run checkpointing for searches and API detections: none"), only git/hybrid do.

**`create_run`** (`executor.py:126`): `filter_hash = sha256(json.dumps(spec, sort_keys=True, separators=(",",":")))`. For a detect run the "filter spec" is the normalised detect spec, so run #166's `filter_hash` `a3a3022e…` is the hash of its detect spec, and its bundle directory is keyed by it.

## 1.4 Run control routes (`serve/app.py`)

| Route | Rule |
|---|---|
| `POST /runs/{id}/cancel` | CSRF-checked. Only `queued`/`running`. Sets the cancel event; if `queued`, also directly writes `cancelled` (guarded `WHERE status='queued'` so it cannot clobber a run that just started). Redirects to `/detections/{id}` for detect runs, `/runs/{id}` otherwise. |
| `POST /runs/{id}/resume` | Only `failed`/`partial`/`cancelled`. Detect runs → `detect_runner`, others → find runner. `reset_run_artifacts(keep_finished = kind=='detect')`, then `status='queued'`, clear timestamps, submit. Searches re-fetch from scratch ("upserts make that safe, only slower"). |
| `POST /vsearch/run` | Parses the spec, creates a run, submits it with a *capturing* runner wrapper so the route can map the original exception (`ThrottledError` → `502 upstream_unavailable` with `retry_after_ms`; `RequestFailed`/`PartialResultsError` → `502`; anything else `500 run_failed`), waits under `asyncio.wait_for(..., request_deadline_seconds())`, then returns `_replay_body` from `run_items`. |
| `GET /vsearch/repos` | Unknown params → `400 invalid_param` with a `difflib` "did you mean" hint over the allowed set (`q, sort, order, per_page, page` + every virtual filter). Results are cached by spec hash in `RunPayloadCache` (`payload_cache.py`, `CACHE_TTL_SECONDS` = 120 — "an identical request inside that window costs zero GitHub calls") and executed through `run_with_deadline` → `executor.submit_call` (priority 0). |

## 1.5 Database access discipline

- **Bounded page reads** (`store/bounded.py`): `bounded(engine, timeout_ms=15_000)` returns an engine *view* sharing the pool, with an `engine_connect` listener that runs `SET LOCAL statement_timeout = 15000`. `SET LOCAL` lasts only for the transaction, so the limit never leaks onto a pooled connection. Why (module docstring): Postgres keeps running a slow page query after the browser gives up; a polling tab piles these up until the pool is exhausted and even cheap status polls time out. Bounding turns that into one fast visible error.
- **Error mapping** (`serve/errors.py`): statement-timeout (`psycopg.errors.QueryCanceled` under `OperationalError`) and pool `TimeoutError` → **503** ("That view took too long" HTML, or `{"error":"database_timeout"}`), so htmx pollers treat it as transient. Other `OperationalError`s fall through to the generic 500 ("Nothing was lost — try again."). 404 renders HTML only for `Accept: text/html`, JSON otherwise.
- **Never `.all()` on big result sets.** Exports stream with server-side cursors in `result.partitions(1000)` ([09](09-detection-persistence-and-exports.md)); the snapshot writer batches 1,000; `_detail_map` reads repo details in batches of `_DETAIL_BATCH = 5000` (`app.py:85`).

## 1.6 The data model: sixteen tables (`store/models.py`)

| Table | Key | Decisions worth knowing |
|---|---|---|
| `owners` | `id BIGINT` (GitHub's), `login CITEXT UNIQUE` | Geo enrichment lives on the owner, not the repo: `location_raw`, `country_iso CHAR(2)`, `geo_confidence`, `geo_version` (resolver version, migration 0019 — changed rules cannot reuse stale classifications), `company`, `blog`, `etag`. |
| `repos` | `id BIGINT` (immutable GitHub id; `autoincrement=False`) | `full_name CITEXT UNIQUE` (renames update it; history in `full_name_history`). `deleted_at` tombstone. Five partial indexes all `WHERE deleted_at IS NULL` (pushed, updated, stars DESC, owner) plus `repos_deleted_idx WHERE deleted_at IS NOT NULL` (tombstone purges, migration 0006). `custom_properties JSONB`, `topics TEXT[]`. CSV imports create rows with **negative placeholder ids** and `node_id = 'import:owner/name'` ([05](05-corpora-and-imports.md)). |
| `full_name_history` | `(repo_id, full_name)` UNIQUE (migration 0005) | Rename/transfer log; `ON DELETE CASCADE` from repos. |
| `geo_cache` | `normalized TEXT` | Normalised location string → `country_iso`, `confidence`, `raw_sample` (nullable since 0002), `resolver_version` (default `'legacy'`), `hits`. |
| `shards` | `id` | Discovery shard state: `kind`, GraphQL `query`, `range_start/end`, `state` (`pending/active/done/incomplete`), `total_count`, `fetched`, `incomplete`. `since_id/since_max/org/tier/watermark` are v1 leftovers. |
| `audit_log` | `id`, indexes on `ts`, `run_id` | One row per GitHub response: `params JSONB`, `status`, `rl_limit/remaining/reset/resource/used`, `retry_after`, `link_next`, `total_count`, `incomplete_results`, `token_fp` (SHA-256 fingerprint, never the token), `latency_ms`, `run_id`, `phase` (0014). |
| `runs` | `id` | `kind CHECK IN ('find','detect')`, `source_run_id → runs.id` (detections point at their search; partial index `runs_source_idx`), `filter_hash`, `filter_spec JSONB`, `status` (`queued/running/done/partial/failed/cancelled`), counters, `result_summary JSONB` (detection summary), `progress_*` (0010/0011), `bundle_dir`. |
| `run_items` | `id` identity; `UNIQUE(run_id, repo_id)` | The frozen per-run snapshot. `repo_id → repos.id ON DELETE SET NULL` (0004: deleting a repo must not destroy history; the downgrade is lossy for NULL rows and says so). `repo_created_at`, `commit_count` (0020: frozen so analysis never re-reads mutable `repos`), `virtuals JSONB`, `detection JSONB` (the per-repo detection rollup). Indexes: `run_items_stars_idx (run_id, stargazers DESC NULLS LAST, repo_id)` (0007 — matches the console's ordering exactly), `run_items_commit_count_idx`. |
| `analysis_snapshots` | `run_id` (PK, cascade) | Versioned cached analysis payload; `schema_version`, `source_finished_at` (staleness check), `build_seconds CHECK (>=0 AND <86400)`. |
| `saved_filters` | `id`, `name UNIQUE` | The library. |
| `app_settings` | `id CHECK = 1` | Single row. CHECKs mirror the form bounds: batch 1–50 (0013 raised it from 20), concurrency 1–100, discovery 1–64, detect 1–64, token mode `single`/`pool4`. |
| `corpora` | `id`, `name UNIQUE` | `source_run_id → runs.id NOT NULL`, `repo_count`, `frozen_at`. A corpus is a *name for a finished search*, not a copy of its rows. |
| `trace_packs` | `version TEXT` | v1 columns (`authors, files, branches, labels, bots, generic_weights, exclusions` — default `["CONVENTIONS.md"]`) plus `schema_version` and `document JSONB` (the full v2 pack, 0025). |
| `detection_evidence` | `id` | `channel CHECK IN ('file','content','author','branch','label','bot','commit_trailer','pr_metadata','issue','hidden_ref')`; `evidence JSONB`; `pack_version → trace_packs.version`; v2 columns `family_id, family_name, observed_as, variant, rule_id, rule_lifecycle, evidence_semantics, forge, role, confidence, provenance_ref, is_current, is_historical, metric_eligibility JSONB, explanatory_note`. Eleven indexes ([09 §9.2](09-detection-persistence-and-exports.md)). |
| `detection_repo_filters` | PK `(run_id, repo_id, agent, channel)` | Compact facet table for run-wide filtering (0018). |
| `detection_checkpoints` | PK `(run_id, repo_id)` | `clean BOOL`, `contribution JSONB` — the repo's share of the run summary, "which cannot be rebuilt from the stored document" (model docstring). |

## 1.7 Migrations: 0001 → 0027, and the locking caveats

| Rev | What | Note |
|---|---|---|
| 0001 | initial schema (owners, repos, full_name_history, geo_cache, shards, audit_log) | |
| 0002 | `geo_cache.raw_sample` nullable | |
| 0003 | console persistence (runs, run_items, saved_filters) | ruling R38: named `0003_console` because 0002 was consumed |
| 0004 | `run_items.repo_id` nullable, `ON DELETE SET NULL`, identity `id` | downgrade lossy for NULL rows (docstring) |
| 0005 | `full_name_history (repo_id, full_name)` UNIQUE | ACCESS EXCLUSIVE lock; dedupe self-join DELETE first |
| 0006 | `repos_deleted_idx` partial index | SHARE lock on `repos` |
| 0007 | `run_items_stars_idx` rebuilt with `NULLS LAST` | drop+create, blocks writes |
| 0008 | `app_settings` single row, seeded with the previous hard-coded values | behaviour unchanged until edited |
| 0009 | `corpora` | |
| 0010 / 0011 | `runs.progress_*`, `progress_started_at` | |
| 0012 | `app_settings.discovery_concurrency` (default 32) | |
| 0013 | batch-size CHECK raised to 1–50 | |
| 0014 | `audit_log.rl_used/run_id/phase`, `audit_run_idx`; batch default 20 → 29 (rewrites stored 20) | |
| 0015 | `app_settings.adaptive` default off | |
| 0016 | detect runs: `runs.kind/source_run_id/result_summary`, `run_items.detection`, `trace_packs`, `detection_evidence` (8 channels) with `de_run_repo_idx`, `de_run_agent_idx`, `de_run_channel_idx`, `de_repo_idx` | |
| 0017 | `app_settings.detect_concurrency` | |
| 0018 | `detection_repo_filters` + backfill; evidence autovacuum `insert_scale_factor 0.02` / `analyze_scale_factor 0.02` | |
| 0019 | `owners.geo_version`, `geo_cache.resolver_version`; clears only derived country/confidence | raw locations and frozen run_items preserved |
| 0020 | `run_items.repo_created_at`, `commit_count` (+ index, non-negative CHECK) | non-concurrent index on `run_items` |
| 0021 | `analysis_snapshots` | |
| 0022 | `de_run_committed_file_repo_idx` partial index | non-concurrent |
| 0023 | channel CHECK gains `content` | |
| 0024 | `app_settings.detect_token_mode` | |
| 0025 | lifecycle trace-pack metadata: `trace_packs.schema_version/document`, the fifteen v2 evidence columns, channel CHECK gains `hidden_ref`, indexes `de_run_family_idx`, `de_run_rule_idx` | non-concurrent indexes |
| 0026 | `detection_checkpoints` | |
| 0027 | evidence facet indexes: `de_run_lifecycle_repo_idx`, `de_run_semantics_repo_idx`, partial `de_run_current_repo_idx`/`de_run_historical_repo_idx`, and covering `de_run_agent_channel_repo_idx`/`de_run_channel_repo_idx` that replace 0016's `de_run_agent_idx`/`de_run_channel_idx` | **built and dropped `CONCURRENTLY` in an autocommit block** "so detection runs keep writing evidence during the upgrade" |

The README's warning stands: 0005–0007 take write-blocking locks, and 0020/0022/0025 build indexes without `CONCURRENTLY`; on a large database run them in a maintenance window. 0027 is the first migration that learned the lesson in code.

## 1.8 Settings: precedence, bounds, presets (`store/settings.py`, `serve/settings_spec.py`)

**Precedence**: `GITCORPUS_*` environment variable → persisted `app_settings` row → `RunSettings` dataclass default. Env-pinned fields render read-only with a "set by environment" badge (`env_pinned_fields()` is "variable is *present*", even if it fails to parse).

**Parsing quirks** (`_parse_env`): booleans accept `1/true/on/yes` and `0/false/off/no`; ints must be > 0 or are ignored; choice fields lowercased. `load_run_settings` clamps `graphql_batch_size` to `MAX_BATCH_SIZE` (50) "instead of failing every run" (env bypasses form bounds) and clamps discovery/detect concurrency to 1–64.

**Defaults vs corpus preset vs what run #166 ran under**:

| Field | `RunSettings` default | "Set to corpus-build limits" (`_CORPUS_VALUES`) | `app_settings` row when #166 ran | Form bounds |
|---|---|---|---|---|
| `max_shards` | 10 | 1,000 | 1,000 | 1–10,000 |
| `max_candidates` | 500 | 100,000 | 100,000 | 1–1,000,000 |
| `max_hydrate` | 200 | 100,000 | 100,000 | 1–1,000,000 (≤ candidates) |
| `max_enrich` | 100 | 100,000 | 100,000 | 1–1,000,000 |
| `request_deadline_seconds` | 3,600 | 86,400 | 86,400 | 60–86,400 |
| `graphql_batch` | true | true | true | — |
| `graphql_batch_size` | 29 | 29 | **20** | 1–50 |
| `adaptive` | false | false | false | — |
| `limiter_max_concurrent` | 10 | 32 | **18** | 1–100 |
| `discovery_concurrency` | 32 | 32 | 32 | 1–64 |
| `detect_concurrency` | 32 | 64 | **64** | 1–64 |
| `detect_token_mode` | `single` | *(not set by the preset)* | **`pool4`** | `single`/`pool4` |

(`app_settings.updated_at` = 2026-11-13 03:41:55 +02:00. Batch 20 and concurrency 18 are the settled single-token operating point from the October 403 storms, not the preset — [02 §2.10](02-github-transport.md).) The defaults are deliberately laptop-sized ("A first run on default limits will intentionally stop after a few hundred candidates and mark itself partial", README). The preset does not touch `detect_token_mode`: choosing `pool4` asserts that four owned accounts' tokens are configured, and the settings page refuses to save it unless exactly four tokens are present ("Set GITHUB_TOKENS to four comma-separated owned/authorized tokens. Their values are never shown or stored.").

Every settings save writes an `audit_log` row with `params = {"app_settings": {"before": …, "after": …}}` (`serve/settings.py::record_settings_change`); the GitHub token is never stored or rendered (`docs/superpowers/plans/2026-10-02-console-settings.md`; dev log "Console settings Phase 2").
