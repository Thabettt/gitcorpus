# 16 — Constants index

[← index](README.md) · [← 15 Known defects](15-known-defects.md)

Every tunable number the system depends on, where it lives (`src/`-relative `file:line` at `dc2804e`, other roots given in full), and the section that explains it. Settings that the operator can change at runtime are in [01 §1.8](01-runtime-substrate.md); environment variables are listed at the end.

## Transport and limits

| Constant | Value | Location | Explained in |
|---|---|---|---|
| `API_VERSION` | `2022-11-28` | `lib/gh_client.py:15` | [02 §2.2](02-github-transport.md) |
| `USER_AGENT` | `gitcorpus/0.0.1` | `lib/gh_client.py:16` | [02 §2.2](02-github-transport.md) |
| `CLIENT_POOL_LIMITS` | 64 connections / 64 keep-alive / 60 s | `lib/gh_client.py:61` | [02 §2.2](02-github-transport.md) |
| default client timeout | 30 s | `lib/gh_client.py:68` | [02 §2.2](02-github-transport.md) |
| `request_with_retry` `max_attempts` | 5 | `lib/gh_client.py:203` | [02 §2.2](02-github-transport.md) |
| `_SECONDARY_PAUSE_CAP` / `_SECONDARY_PAUSE_JITTER` | 480 s / 30 s | `lib/gh_client.py:82-83` | [02 §2.10](02-github-transport.md) |
| `_MAX_SAME_HOST_REDIRECTS` | 3 | `lib/gh_client.py:86` | [02 §2.2](02-github-transport.md) |
| `RESOURCE_SPECS` | search 30/60 s · core 5,000/3,600 s · code_search 10/60 s · graphql 5,000/3,600 s | `limiter/buckets.py:10` | [02 §2.4](02-github-transport.md) |
| `_CONCURRENCY_RETRY_AFTER` | 0.5 s | `limiter/buckets.py:18` | [02 §2.4](02-github-transport.md) |
| `_MIN_KEY_TTL` | 3,600 s | `limiter/buckets.py:19` | [02 §2.4](02-github-transport.md) |
| backoff | `min(480, 60·2^attempt) + jitter`, fail-loud at attempt 5 | `limiter/classifier.py:62` | [02 §2.3](02-github-transport.md) |
| `_TRANSPORT_MAX_ATTEMPTS` / `_TRANSPORT_BACKOFF_CAP` | 3 / 15 s | `limiter/classifier.py:123-124` | [02 §2.3](02-github-transport.md) |
| secondary streak window | 600 s | `limiter/secondary.py:9` | [02 §2.5](02-github-transport.md) |
| `_WRITER_QUEUE_DEPTH` (audit) / batch | 4 / 100 | `lib/audit.py:145` | [02 §2.6](02-github-transport.md) |
| `MAX_BATCH_SIZE` / `DEFAULT_BATCH_SIZE` | 50 / 29 | `lib/graphql_batch.py:28-29` | [02 §2.7](02-github-transport.md) |
| `_MAX_SECONDARY_HITS_PER_RUN` | 15 | `lib/graphql_batch.py:31` | [02 §2.7](02-github-transport.md) |
| `_MAX_FALLBACK_WORKERS` | 16 | `lib/graphql_batch.py:33` | [02 §2.7](02-github-transport.md) |
| adaptive `MIN/MAX_WINDOW`, `MIN/MAX_BATCH` | 8/48, 10/29 | `limiter/adaptive.py:12-15` | [02 §2.8](02-github-transport.md) |
| `DEFAULT_REQUEST_DEADLINE_SECONDS` / `DEFAULT_CLONE_TIMEOUT_SECONDS` | 3,600 / 1,800 | `lib/deadlines.py:7-8` | [02 §2.9](02-github-transport.md) |

## Find pipeline

| Constant | Value | Location | Explained in |
|---|---|---|---|
| `KEYWORD_LIMIT` / `OPERATOR_LIMIT` | 256 chars / 5 | `lib/qualify.py:48-49` | [03 §3.2](03-find-pipeline.md) |
| filter-spec page defaults / ranges | per_page 20 (1–100), max_pages 3 (1–10) | `serve/filter_spec.py:27-30` | [03 §3.1](03-find-pipeline.md) |
| `MAX_ALIASES` (count probes/query) | 20 | `discover/graphql_search.py:20` | [03 §3.4](03-find-pipeline.md) |
| `PAGE_SIZE` / `MIN_PAGE_SIZE` | 100 / 25 | `discover/graphql_search.py:21-22` | [03 §3.4](03-find-pipeline.md) |
| planner `max_fetchable` / `scan_target` / `min_date` | 1,000 / 4,000 / 2008-01-01 | `scheduler/shard_planner.py:142` | [03 §3.4](03-find-pipeline.md) |
| `_MAX_PROBE_CONCURRENCY` | 8 | `discover/pipeline.py:31` | [03 §3.4](03-find-pipeline.md) |
| `_UPSERT_EVERY_PAGES` / `_UPSERT_EVERY_ITEMS` | 10 / 1,000 | `discover/pipeline.py:32-33` | [03 §3.4](03-find-pipeline.md) |
| `HYDRATION_CONCURRENCY_CEILING` | 32 | `serve/runner.py:65` | [03 §3.5](03-find-pipeline.md) |
| `_ID_BATCH` | 5,000 | `serve/runner.py:64` | [03 §3.5](03-find-pipeline.md) |
| `_APPLY_BATCH` / `_APPLY_QUEUE_DEPTH` | 500 / 20 | `hydrate/tail.py:28-29` | [03 §3.5](03-find-pipeline.md) |
| upsert batch | 500 | `store/upserts.py:396` | [03 §3.6](03-find-pipeline.md) |
| `_OWNERS_LOCK` (advisory lock key) | `0x6F776E657273` ("owners") | `store/upserts.py:54` | [03 §3.6](03-find-pipeline.md), [15](15-known-defects.md) R-3 |
| `FIELD_COSTS` | record 0 · mirror 1 · single 2 · batched 3 · deep 4; page depth keeps ≤ 2 | `enrich/cost_planner.py` | [03 §3.7](03-find-pipeline.md) |
| `GEO_RESOLVER_VERSION` | `2026-11-precision-v1` | `enrich/geo_resolver.py:61` | [04 §4.2](04-geo-resolution.md) |
| `_MAX_LOCATION_CHARS` / `_MEMO_MAX` | 512 / 4,096 | `enrich/geo_resolver.py:62, 1672` | [04 §4.2](04-geo-resolution.md) |
| GeoNames dominance ratio | 3× | `enrich/geo_resolver.py:1223` | [04 §4.2](04-geo-resolution.md) |

## Runtime and console

| Constant | Value | Location | Explained in |
|---|---|---|---|
| `_SNAPSHOT_BATCH` | 1,000 | `serve/executor.py:173` | [01 §1.3](01-runtime-substrate.md) |
| progress throttle | 1.0 s | `serve/executor.py:481` | [01 §1.3](01-runtime-substrate.md) |
| run error cap | 300 chars | `serve/executor.py:100` | [01 §1.3](01-runtime-substrate.md) |
| `PAGE_STATEMENT_TIMEOUT_MS` | 15,000 | `store/bounded.py:16` | [01 §1.5](01-runtime-substrate.md) |
| `JSON_BODY_LIMIT_BYTES` / `UPLOAD_BODY_LIMIT_BYTES` | 1 MiB / 10 MiB (`/detections/new` uncapped) | `serve/middleware.py:57-58` | [01 §1.2](01-runtime-substrate.md) |
| `CACHE_TTL_SECONDS` (`/vsearch/repos`) | 120 | `serve/payload_cache.py:12` | [01 §1.4](01-runtime-substrate.md) |
| `HEALTH_TIMEOUT_SECONDS` / `HEALTH_CACHE_SECONDS` | 0.25 / 5.0 | `serve/pages.py:54-55` | [11 §11.4](11-console.md) |
| `TABLE_PAGE_SIZE` | 50 | `serve/pages.py:57` | [11 §11.7](11-console.md) |
| `DETECTIONS_PAGE_SIZE` / `DETECTION_REPOS_PAGE_SIZE` / `DETECTION_REPO_EVIDENCE_CAP` | 15 / 25 / 300 | `serve/detect.py:66-68` | [09 §9.3](09-detection-persistence-and-exports.md) |
| `EVIDENCE_BATCH_ROWS` / `DETECT_REPO_BATCH_ROWS` | 1,000 / 1,000 | `serve/runs.py:189-190` | [09 §9.5](09-detection-persistence-and-exports.md) |
| `LOW_DISK_THRESHOLD_MB` | 2,048 | `enrich/cloner.py:23` | [08 §8.6](08-git-hybrid-detection.md) |
| clone size factors | shallow 1.0 · file_only 0.25 · windowed 0.5 · detect 0.006 | `enrich/cloner.py:40-43` | [08 §8.3](08-git-hybrid-detection.md) |

## Detection: rules and API

| Constant | Value | Location | Explained in |
|---|---|---|---|
| `content_byte_limit` / `content_candidate_limit` (pack defaults) | 131,072 / 64 | `detect/packs.py:255-256` | [06 §6.7](06-trace-packs.md) |
| `DEFAULT_GENERIC_WEIGHTS` / `DEFAULT_EXCLUSIONS` | `{"AGENTS.md": 0.3}` / `("CONVENTIONS.md",)` | `detect/packs.py:19-20` | [06 §6.3](06-trace-packs.md) |
| `_MAX_REGEX_LENGTH` | 2,000 | `detect/structured.py:14` | [06 §6.7](06-trace-packs.md) |
| `MAX_CONTENT_BYTES` (v1 classifier) | 200,000 | `detect/content_attribution.py:33` | [06 §6.8](06-trace-packs.md) |
| content snippet cap | 160 chars, after redaction | `detect/content_attribution.py:266, 286` | [06 §6.8](06-trace-packs.md) |
| commit-message excerpt | 30 chars before, 70 after, cut to 100 after redaction | `detect/attribution.py:395` | [06 §6.3](06-trace-packs.md) |
| `redact_span` address search margin | 320 chars each side | `detect/attribution.py:389` | [15](15-known-defects.md) D-21 |
| `HEADLINE_CATEGORIES` | `{active, legacy-only}` | `detect/packs.py:66` | [07 §7.7](07-api-detection.md) |
| `_USE_SEMANTICS` (lower bound) | `{activity, authorship, generated_code}` | `detect/orchestrator.py:47` | [07 §7.7–7.8](07-api-detection.md) |
| `adoption_level` thresholds | 0/None none · <0.01 experimental · <0.05 limited · <0.20 consistent · ≥0.20 pervasive | `detect/attribution.py:404` | [07 §7.7](07-api-detection.md) |
| `DEFAULT_WINDOWS` | commits 100 · prs 100 · issues 100 (1–1,000) | `serve/detect_spec.py:8` | [07 §7.1](07-api-detection.md) |
| `FIXED_API_TOKEN_COUNT` | 4 | `detect/token_pool.py:17` | [07 §7.3](07-api-detection.md) |
| `TOKEN_RESERVE` | 400 | `detect/token_pool.py:21` | [07 §7.3](07-api-detection.md) |
| `INITIAL_` / `MAX_PER_TOKEN_CONCURRENCY` | 2 / 3 | `detect/token_pool.py:22-23` | [07 §7.3](07-api-detection.md) |
| `_SUCCESS_RAMP_RESPONSES` | 40 | `detect/token_pool.py:24` | [07 §7.3](07-api-detection.md) |
| `_SECONDARY_DEFAULT_WAIT` / `_LEASE_POLL_SECONDS` | 60 s / 0.25 s | `detect/token_pool.py:25-26` | [07 §7.3](07-api-detection.md) |
| cost profile | core = file calls; graphql = history 1 + PR 3 + issue 2 | `detect/token_pool.py:72` | [07 §7.3](07-api-detection.md), [15](15-known-defects.md) D-12 |
| `_CANCEL_POLL_SECONDS` | 0.25 s | `detect/orchestrator.py:49` | [07 §7.4](07-api-detection.md) |
| `_FAILURE_NOTE_LIMIT` / `_FAULT_NOTE_LIMIT` | 300 / 200 chars | `detect/orchestrator.py:48`, `detect/channels.py:46` | [07 §7.4](07-api-detection.md) |
| `_CONTENT_PROBE_LIMIT` / `_TRUNCATED_PROBE_LIMIT` | 5 / 20 | `detect/channels.py:44-45` | [07 §7.6](07-api-detection.md) |
| `_GRAPHQL_BODY_ATTEMPTS` / retry base | 3 / 0.5 s | `detect/channels.py:48-49` | [07 §7.6](07-api-detection.md) |
| `_PR_FALLBACK_PAGE_SIZES` | (50, 25, 10) | `detect/channels.py:50` | [07 §7.6](07-api-detection.md) |
| PR query inner limits | labels 20 · comments 50 · reviews 50 · commits 100 | `detect/channels.py:892` | [07 §7.6](07-api-detection.md) |
| `_REST_CALLS_PER_REPO` | file 3.0 · hidden_ref 6.0 | `detect/estimate.py:9` | [07 §7.9](07-api-detection.md) |
| `_BROAD_CONTENT_REST_CALLS` | 5.5 | `detect/estimate.py:22` | [07 §7.9](07-api-detection.md) |
| `MEASURED_SECONDS_PER_REPO` | 15.0 | `detect/estimate.py:25` | [07 §7.9](07-api-detection.md) |
| `_FOUR_TOKEN_RESERVE` (estimate) | 400 | `detect/estimate.py:27` | [07 §7.9](07-api-detection.md) |

## Detection: git and hybrid

| Constant | Value | Location | Explained in |
|---|---|---|---|
| `GitScanConfig` defaults | depth 100 · workers 16 · attempts 4 · retry 1.0 s · gate 32 (serve passes workers = detect_concurrency, processes = 4) | `detect/git_orchestrator.py:101` | [08 §8.6](08-git-hybrid-detection.md) |
| `_PR_FETCH_CHUNK_REFS` | 2,000 | `detect/gitio.py:36` | [08 §8.4](08-git-hybrid-detection.md) |
| `_LS_REMOTE_TIMEOUT` / `_PR_CHUNK_TIMEOUT` / `_REMOTE_REFS_TIMEOUT` | 120 / 600 / 30 s | `detect/gitio.py:37-43` | [08 §8.4](08-git-hybrid-detection.md) |
| `_MONSTER_PR_THRESHOLD` | 500 PR refs | `detect/gitio.py:41` | [08 §8.6](08-git-hybrid-detection.md) |
| `_STDERR_LIMIT` / error tail | 200 / 160 chars | `detect/gitio.py:28, 121` | [08 §8.3](08-git-hybrid-detection.md) |
| `_DEFAULT_OP_TIMEOUT` / `_DEFAULT_REPO_TIMEOUT` (cat-file) | 60 / 180 s | `detect/repo_walk.py:29-30` | [08 §8.5](08-git-hybrid-detection.md) |
| `_VERIFY_MAX_PER_REPO` / `_MAX_MISMATCHES` | 2 / 3 | `detect/repo_walk.py:22-23` | [08 §8.5](08-git-hybrid-detection.md) |
| `_PR_WORKERS_PER_TOKEN` / `_PR_MAX_WORKERS` | 3 / 12 | `detect/git_orchestrator.py:91-92` | [08 §8.8](08-git-hybrid-detection.md) |
| `_DEFAULT_PR_GATE_PERMITS` | 32 | `detect/git_orchestrator.py:96` | [08 §8.6](08-git-hybrid-detection.md) |
| `_PERSIST_ATTEMPTS` | 3 | `detect/git_orchestrator.py:435` | [08 §8.7](08-git-hybrid-detection.md) |
| breaker `trip_after` / `base_cooldown` / `max_cooldown` | 5 / 30 s / 600 s | `detect/breaker.py:48-50` | [08 §8.6](08-git-hybrid-detection.md) |
| sidecar `_DEFAULT_LOOKAHEAD` / `_DEFAULT_FAILURE_LIMIT` | 256 / 25 | `detect/pr_sidecar.py:35-36` | [08 §8.8](08-git-hybrid-detection.md) |
| `MARKER_NAME` | `.gitcorpus-clone-done` | `enrich/cloner.py:20` | [08 §8.3](08-git-hybrid-detection.md) |

## Labelling tool (`scripts/trace_pack_validation_sample.py`)

| Constant | Value | Location | Explained in |
|---|---|---|---|
| `N_SOLE` / `N_CORROBORATED` | 40 / 20 per stratum | `scripts/trace_pack_validation_sample.py:63-64` | [06 §6.11](06-trace-packs.md) |
| `RESERVE_SHARE` | 0.20 | `scripts/trace_pack_validation_sample.py:65` | [06 §6.11](06-trace-packs.md) |
| `MIN_PER_LINE_CLASS` | 5 | `scripts/trace_pack_validation_sample.py:66` | [06 §6.11](06-trace-packs.md) |
| `CAP_PER_REPO_PER_STACK` / `CAP_REPOS_PER_OWNER` | 2 / 3 | `scripts/trace_pack_validation_sample.py:67-68` | [06 §6.11](06-trace-packs.md) |
| `STRONG_LOWER_BOUND` | 0.90 (Wilson lower bound) | `scripts/trace_pack_validation_sample.py:69` | [06 §6.11](06-trace-packs.md) |
| `HELD_OUT_STRATUM` / `HELD_OUT_SIZE` | `gitignore-held-out` / 20 | `scripts/trace_pack_validation_sample.py:70-71` | [15](15-known-defects.md) L-7 |
| `AUDIT_SIZES` / `AUDIT_SOLE_SHARE` | V 50 · H 25 · C 10 · D 15 / 2⁄3 | `scripts/trace_pack_validation_sample.py:603-604` | [06 §6.11](06-trace-packs.md) |
| rater-sheet opaque id | `R` + 3 digits; key columns `sheet, opaque_id, item_id, repo` | `scripts/trace_pack_validation_sample.py:90` | [15](15-known-defects.md) L-8 |

## Analysis

| Constant | Value | Location | Explained in |
|---|---|---|---|
| `ANALYSIS_SNAPSHOT_VERSION` | `analysis-2026-11-11-v6` | `serve/analysis.py:40` | [10 §10.4](10-analysis.md) |
| `FINGERPRINT_LIMIT` / `WEALTH_MIN_REPOS` | 5 / 10 | `serve/analysis.py:38-39` | [10 §10.2](10-analysis.md) |
| `SMALL_STRATUM_N` / `STUDY_CUTOFF` | 10 / 2025-01-01 | `serve/adoption_metrics.py:21-22` | [10 §10.2](10-analysis.md) |
| SLO thresholds | see table | `serve/metrics.py:14` | [11 §11.6](11-console.md) |

## Environment variables

| Variable | Default | Effect | Explained in |
|---|---|---|---|
| `DATABASE_URL` | — | required | [01](01-runtime-substrate.md) |
| `GITHUB_TOKEN` / `GITHUB_TOKENS` | — | tokens; `GITHUB_TOKENS` wins; Windows registry refresh fills missing | [01 §1.1](01-runtime-substrate.md), [02 §2.2](02-github-transport.md) |
| `REDIS_URL`, `GITCORPUS_REDIS_STRICT` | fakeredis fallback / unset | limiter backend; strict forbids fallback | [02 §2.4](02-github-transport.md) |
| `GITCORPUS_HOST` / `GITCORPUS_PORT` | 127.0.0.1 / 8000 | bind | [01 §1.1](01-runtime-substrate.md) |
| `GITCORPUS_ALLOWED_HOSTS` | loopback | TrustedHost extras | [01 §1.2](01-runtime-substrate.md) |
| `GITCORPUS_REQUEST_DEADLINE_SECONDS`, `GITCORPUS_CLONE_TIMEOUT_SECONDS` | 3,600 / 1,800 | deadlines | [02 §2.9](02-github-transport.md) |
| `GITCORPUS_MAX_SHARDS/CANDIDATES/HYDRATE/ENRICH`, `GITCORPUS_GRAPHQL_BATCH(_SIZE)`, `GITCORPUS_ADAPTIVE`, `GITCORPUS_MAX_CONCURRENT`, `GITCORPUS_DISCOVERY_CONCURRENCY`, `GITCORPUS_DETECT_CONCURRENCY`, `GITCORPUS_DETECT_TOKEN_MODE` | see [01 §1.8](01-runtime-substrate.md) | pin settings | [01 §1.8](01-runtime-substrate.md) |
| `GITCORPUS_CLONES_ROOT` | `clones` | detection clone root (put it off OneDrive) | [08 §8.6](08-git-hybrid-detection.md) |
| `GITCORPUS_GIT_BIN` | `git` on PATH | git executable | [08 §8.3](08-git-hybrid-detection.md) |
| `GITCORPUS_PR_GATE` | 32 | monster fetch permits | [08 §8.6](08-git-hybrid-detection.md) |
| `GITCORPUS_CATFILE_OP_TIMEOUT_SECONDS` / `…_REPO_TIMEOUT_SECONDS` | 60 / 180 | cat-file watchdogs | [08 §8.5](08-git-hybrid-detection.md) |
| `GITCORPUS_WALK_VERIFY_PCT` | 0 | rev-list verification sampling | [08 §8.5](08-git-hybrid-detection.md) |
| `GITCORPUS_PHASE_METRICS` | unset | per-repo phase timing JSONL | [08 §8.9](08-git-hybrid-detection.md) |
| `GITLAB_TOKEN`, `GITLAB_API_URL` | unset / `https://gitlab.com/api/v4` | the bounded GitLab collector's token (sent as `PRIVATE-TOKEN`) and base URL | [07 §7.5](07-api-detection.md), [15](15-known-defects.md) D-14 |
| `GITCORPUS_CODE_VERSION` | unset (read from `git`) | pins the code version recorded in bundles and summaries, for installs without a git checkout | [01 §1.3](01-runtime-substrate.md) |
| `TEST_DATABASE_URL`, `GITCORPUS_REQUIRE_TEST_DB`, `UPDATE_GOLDEN` | — | test infrastructure | [12](12-quality-gates.md) |
