# 02 — Talking to GitHub: client, limiter, classifier, audit, GraphQL batch engine

[← index](README.md) · [← 01 Runtime substrate](01-runtime-substrate.md) · [03 Find pipeline →](03-find-pipeline.md)

Every byte gitcorpus gets from GitHub's REST and GraphQL APIs passes through one function, `lib/gh_client.request_with_retry`, guarded by one limiter, judged by one classifier, and recorded by one audit record. The Find pipeline, the hybrid PR sidecar and API detection all sit on top; only git traffic (clones, fetches, the ls-refs probe to `github.com`) bypasses it ([08](08-git-hybrid-detection.md)). This file explains each layer and the incidents that shaped it.

Code: `lib/gh_client.py`, `limiter/buckets.py`, `limiter/classifier.py`, `limiter/secondary.py`, `limiter/adaptive.py`, `lib/audit.py`, `lib/graphql_batch.py`, `lib/deadlines.py`. Docs: `design/corpus-building-efficient-engineering.md`, `design/runtime-audit-and-adaptive-control.md`, `design/run-limits.md`, `findings/01-…06-*.md`, `docs/superpowers/plans/2026-10-09-quota-limiter-utilization.md`, `…-adaptive-rate-controller.md`, `…-transport-pipeline-efficiency.md`, `docs/findings/2026-10-08-hydration-profile.md`, `docs/findings/2026-10-09-adaptive-soak.md`.

---

## 2.1 The meters (GitHub's rules, as the code encodes them)

| Resource | Budget | Where gitcorpus uses it |
|---|---|---|
| `core` (REST) | 5,000 requests/hour per account | hydration fallback, trees, contents, owner REST, `since` scan, org/user enumeration, API detection `file` channel |
| `graphql` | 5,000 **points**/hour per account; a query costs `round(connections ÷ 100)`, minimum 1 | discovery (count probes + search pages), batched hydration, file presence, owner location, API detection history/PR/issue queries |
| `search` (REST) | 30 requests/minute | **no longer used by any shipped path** (bucket retained) |
| `code_search` | 10 requests/minute | none |
| secondary limits | undocumented, behaviour-based ("burst", concurrency, CPU time) | punished by `403`/`429` with `retry-after`; avoided by steady pacing |

Facts verified live and recorded in the dev log: duplicate same-type qualifiers in a search query are a **union**, not an AND; repository search stops at 1,000 results (page 11 at `per_page=100` → `422 "Only the first 1000 search results are available"`); `total_count` drifts (38,820 → 38,823 → 38,833 over ~5 h for one query); search pagination has no stability guarantee; `x-github-sso: partial-results; organizations=…` rides on a `200` and silently withholds orgs, while `required; url=…` is a `403`; ETag revalidation answering `304` does not count against the primary limit.

**The one-point batch.** A GraphQL query costs 1 point whether it fetches 1 repo or 29 aliased repos — 29 is "the largest batch that still costs one GraphQL point" for the hydration query's connection shape. That arithmetic is why `DEFAULT_BATCH_SIZE = 29` (migration 0014 moved the default from 20) and why batched hydration is ~29× cheaper than REST per repo.

## 2.2 The client (`lib/gh_client.py`)

- Constants: `API_BASE = https://api.github.com`, `API_VERSION = 2022-11-28` (sent as `X-GitHub-Api-Version` and stored in every run row), `User-Agent: gitcorpus/0.0.1`, `Accept: application/vnd.github+json`.
- `create_client(token, timeout=30.0)`: `httpx.Client` with `Limits(max_connections=64, max_keepalive_connections=64, keepalive_expiry=60 s)` and **`trust_env=False`** — no ambient proxy or `.netrc` can change where a token goes.
- **Tokens** (`load_tokens`): `GITHUB_TOKENS` (comma-separated) wins when it parses to ≥ 1 token, else `GITHUB_TOKEN` (ruling R7). `token_fingerprint = sha256(token)[:12]` — the only form that ever reaches logs, audit rows, Redis keys or the UI. Searches and hydration use the first token; the four-token pool is detection-only ([07 §7.3](07-api-detection.md)).
- **Credential host allowlist**: `request_with_retry(auth=True)` refuses any URL whose scheme/host is not `https://api.github.com` (`ValueError("refusing to send credentials to non-GitHub host")`), and refuses to follow a redirect off that host (`RequestFailed(…, "refusing to send credentials across a non-GitHub API redirect")`). A `Link` header or a `Location` can never exfiltrate a token.
- **Redirects** are followed manually for `GET`/`HEAD` only (`301/302/303/307/308`, at most `_MAX_SAME_HOST_REDIRECTS = 3`), and the conditional headers `If-None-Match`/`If-Modified-Since` are **dropped on redirect** — "Validators belong to the original resource. A rename redirect targets a different URL whose representation has a different ETag/Last-Modified contract."

### The retry loop (`request_with_retry`)

```
loop:
  resource = core | graphql | search | code_search          (from the URL path)
  limiter.acquire(resource, token_fp)  → denied? sleep retry_after (+ jitter ≤ 1 s),
                                          bounded by the run Deadline; after max_attempts denials → ThrottledError
  send; release the concurrency slot in `finally`
  transport error → classify_transport: ≤ 3 attempts, delay min(15, 2·2^k) + jitter
  on_response(response, latency_ms)   (audit hook)
  limiter.update_from_headers(...)
  3xx (GET/HEAD) → follow (rules above)
  if not retry_5xx and status ∈ {502, 504} → return as-is   (the batch engine handles timeouts itself)
  x-github-sso: partial-results → PartialResultsError         (never silently accept withheld orgs)
  status ∉ {403, 429, 422, 500, 502, 503, 504} → return it (a status < 400 also resets the secondary streak)
  classify(...) → RETRY_AFTER | WAIT_RESET | BACKOFF → sleep and retry (max_attempts, default 5)
                  for 403/429: streak = secondary.hit(); wait = min(480, wait·2^(streak−1)) + jitter·30;
                               limiter.pause_at_least(resource, wait)   (pause the bucket for everyone)
                  anything else → return the response to the caller
```

Every sleep goes through `_sleep_with_cancellation` (1-second slices with `cancellation.check()` between them — "Sleep in short slices while a run is cancellable so Stop stays responsive") and `Deadline.bound_wait` (a wait longer than the run's remaining deadline raises `DeadlineExceededError` immediately instead of sleeping past it).

## 2.3 The classifier (`limiter/classifier.py`)

Every non-success maps to exactly one action ("No loop without a limit; no silent degradation"):

| Condition | Action | Sleep |
|---|---|---|
| `x-github-sso: partial-results` | `FAIL_LOUD` | — |
| `401` | `FAIL_LOUD` ("unauthorized") | — |
| `2xx`, `304` | `FREE` | — |
| `403`/`429` with `retry-after` (seconds **or HTTP-date**) | `RETRY_AFTER` | the header |
| `403`/`429` with `x-ratelimit-remaining: 0` and a reset | `WAIT_RESET` | `reset − now` |
| `403`/`429` otherwise | `BACKOFF` until attempt 5, then `FAIL_LOUD` | `min(480, 60·2^attempt) + jitter` |
| `422` with error code `custom` (spam signature) | `BACKOFF` until attempt 5 | as above |
| `422` "only the first 1000" | `SHARD` | — (the planner keeps shards under the cap, so this no longer fires) |
| `422` otherwise | `FIX` (validation failed) | — |
| `500/502/503/504` | `BACKOFF` until attempt 5 | as above |
| anything else | `FIX` | — |

`rate_limit_wait(headers, now)` is reused by the GraphQL engine for a `200` whose body carries rate-limit error text: the bucket is paused instead of hot-requeueing (a 2026-10-09 fix).

## 2.4 The limiter (`limiter/buckets.py`)

A Redis-backed fixed-window counter **plus** a concurrency-slot counter, per `(resource, token_fp)`, implemented as Lua scripts so each decision is atomic across threads and processes.

- Keys `gitcorpus:rl:<resource>:<token_fp>` (a hash: `window_end`, `count`, `slots`, `paused_until`, `gh_reset`); TTL `max(2 × window, 3600) + 1` s.
- `RESOURCE_SPECS`: search (30, 60 s), core (5,000, 3,600 s), code_search (10, 60 s), graphql (5,000, 3,600 s).
- **`acquire`**: if `paused_until > now` → deny with the remaining pause; reset the window if expired (first use anchors `window_end = now + window`); if `count >= limit` → deny until `window_end`; if `slots >= max_concurrent` → deny with `retry_after = 0.5` s; else increment both and allow. **`release`** decrements the slot (floor 0).
- **`update_from_headers`**: `remaining == 0` with a reset → pause until the reset; then **reconcile** our count with GitHub's (`limit − remaining`, using the response's `x-ratelimit-limit` when present). The reconcile script's rules came from an incident documented in its comment: "A response that was in flight across a reset arrives carrying the *previous* window's usage; folding that into the new window's count once parked every worker for ~55 minutes per hour." So: a header whose reset is already past is ignored; a header from an older window than the stored `gh_reset` is ignored; a newer window replaces our count; the same window only ever *raises* the count (in-flight calls are not yet in the header). And the local window is re-anchored to GitHub's `x-ratelimit-reset` instead of `floor(now / window)` (2026-10-09).
- `pause_at_least` never shortens an existing pause. `bound_concurrency(n)` temporarily raises `max_concurrent` (used to let discovery's 32 workers through a deps object built with 10 slots — see 2.7).
- **Redis fallback** (`serve/runner._redis_or_fake`): no `REDIS_URL`, or an unreachable one → `fakeredis` with a logged warning; `/health` adds `redis_degraded: true` when `REDIS_URL` is set but unreachable; `GITCORPUS_REDIS_STRICT=1` makes that a hard failure. Tests use `fakeredis[lua]` so the Lua runs hermetically (ruling R8).

## 2.5 Secondary-limit tracking (`limiter/secondary.py`)

A process-wide `SecondaryTracker`: consecutive-hit **streak** (reset by any success, or after 600 s without a hit) and a lifetime **total**. The streak doubles the 403/429 wait (2.2); the total feeds the GraphQL engine's per-run circuit breaker (`_MAX_SECONDARY_HITS_PER_RUN = 15`, 2.7) and the adaptive controller.

## 2.6 The audit trail (`lib/audit.py`)

One `AuditRecord` per GitHub **response**: `ts, query_hash (sha256 of canonical params), params, etag_sent, status, rl_limit, rl_remaining, rl_reset, rl_resource, rl_used, retry_after, link_next, total_count, incomplete_results, token_fp, latency_ms, run_id, phase`. `record_from_response` parses the body once and caches it in `response.extensions["gitcorpus.json"]` (`cached_json`) so collectors, the points ledger and the token pool never re-parse a large payload.

- **Phases**: `count`, `discovery`, `hydration`, `enrich`, `detect:file`, `detect:history`, `detect:prs`, `detect:issues`, `detect:hidden-refs`, `detect:pr-metadata`, `preflight`. Legacy callers without a `run_id` default to `count`/`discovery` rather than `NULL`.
- **`AuditBuffer`**: `add()` never touches the database; records are batched (100) onto a daemon writer through a bounded queue of 4 batches, so "a network worker never blocks on the audit INSERT unless the writer is more than four batches behind". `flush()` is a barrier that drains, stops the writer and re-raises the first write failure.
- **`PointsLedger`**: thread-safe `{phase: {points, responses}}` summed from each body's `rateLimit.cost`; stored as `field_stats.points` in the bundle (and for detections, `field_stats.points` per `detect:*` phase).
- **`slo_snapshot`** (window = last 1,000 audit rows): latest `graphql` `rl_remaining`, `incomplete_results` ratio, `422` rate, `403+429` rate, p95 latency (`percentile_cont(0.95)`), shard coverage (done+incomplete / all), geo unmatched rate (owners with a location but `unmatched`). Rendered by `/metrics` with warn/fail thresholds ([11](11-console.md)).

## 2.7 The GraphQL batch engine (`lib/graphql_batch.py`)

A generic engine: an **adapter** builds a query for a set of aliases and parses the response into per-key values and failures; the engine handles chunking, concurrency, retries, fallbacks, pacing and accounting. Adapters: repo hydration (`hydrate/graphql_repo.py`), file presence (`enrich/graphql_file_presence.py`), owner location (`enrich/graphql_owner_location.py`).

**Contract of `fetch_batch(adapter, keys, …)`**:

1. De-duplicate keys; `attempts[key] = 1` (so `max_attempts` means total POSTs, matching `request_with_retry` — ruling R5).
2. Chunk into `adapter.batch_size` (1–50, default 29); with the adaptive controller, one contiguous run sliced live at dispatch to the controller's current batch size.
3. A `ThreadPoolExecutor(concurrency)` (or the adaptive ceiling) posts chunks; the cancellation context is copied into workers.
4. Per response: `401` → `GraphQLAuthError` (the whole run fails loudly); non-200 → `RequestFailed`; non-JSON or non-object → `MalformedResponse`. GraphQL `errors[]` with a `path` whose first element is an alias fail only that key; path-less errors are batch errors.
5. **Isolation contract**: "one bad repo never cuts off its neighbours". Values for resolved keys are kept; each failed key either (a) is **requeued** if the batch error is transient (`timeout`, `timed out`, `resource limits`, `something went wrong`, `try again`, `temporarily`, `rate limit`, `secondary rate`, `abuse`, or HTTP 499/502/504) — and requeued chunks are **split in half** so a poisoned key isolates itself in log₂ steps — or (b) goes to the **per-key REST fallback**, run on a separate pool of ≤ 16 workers. A fallback that raises becomes a typed `unresolved` entry with the reason; `None` from a fallback means "handled" (e.g. a tombstoned repo). Proven by `tests/integration/test_hydrate_batch.py::test_one_bad_repo_falls_back_to_rest_without_touching_its_neighbours`.
6. **Brakes**: the run `Deadline` (keys left when it expires → `unresolved: "run deadline exceeded"`, `stats.deadline_hit`); 15 secondary-limit hits in one run → remaining keys `unresolved: "secondary rate limit budget exhausted"`; with the adaptive controller, the point reserve (below).
7. `allow_requests=False` (the settings' "GraphQL batching" toggle off) routes **every** key through the REST fallback — "a fallback-only mode … instead of deleting the batching engine".
8. `BatchStats`: `keys, requests, values, fallbacks, handled, unresolved, requeues, deadline_hit, deferred, points_cost, points_used, points_remaining, adaptive{…}`, persisted in the bundle's `field_stats`.

**The silent-fallback incident.** Until 2026-10-06 the hydration query asked for `owner { databaseId … }`; `databaseId` does not exist on the `RepositoryOwner` interface, so GitHub answered `200` with a per-alias `undefinedField` error for *every* repo and every batch silently fell back to REST "since day one". Run #1's own bundle proved it: `requests: 10, values: 0, handled: 200` (two REST calls per repo). Fixed with `... on User { databaseId } ... on Organization { databaseId }`; the lesson is why `BatchStats` (values vs fallbacks vs handled) is persisted for every run.

**The slot-cap incident** (`docs/findings/2026-10-08-hydration-profile.md`). The first live validation of GraphQL discovery "finished fast by failing": 58 s, 192 shards, **176 incomplete**, 83 responses — because `build_deps` caps the `graphql` bucket at `max_concurrent = 10` slots while the discovery pool ran 32 workers, and denied workers exhausted their retries. With 32 slots: 97.3 s, 39,005 ids, 0 incomplete, 99.99% overlap with the spike. Fix: the discovery phase binds the limiter to `discovery_concurrency` (`bound_concurrency`), and hydration snapshots `min(limiter_max_concurrent, HYDRATION_CONCURRENCY_CEILING = 32)`.

## 2.8 The adaptive controller (`limiter/adaptive.py`) — built, measured, off by default

An AIMD window + batch-size guard + quota pacer + whole-pool pause, used only by batched hydration when the `adaptive` setting (or `GITCORPUS_ADAPTIVE`) is on. Defaults (`AdaptiveConfig`): window 20 within [8, 48]; batch 20 within [10, 29]; on a **drop** (throttled, 403/429, 499/502/504, or rate-limit text) the window halves and a 120 s cooldown starts; on a drop, a guard (transient error) or a slow p95 (> 7,000 ms over the last 50 latencies) the batch shrinks ×0.7; 50 clean batches grow the batch by 1; the window grows by 1 only after a 300 s dwell, outside cooldown, and only if the pool is at least half used. The pacer refills tokens at `(remaining − 400) / seconds_to_reset` with a burst of 4; `should_stop()` once `remaining ≤ 400` or the pacer wait exceeds 30 s → remaining keys are marked `deferred: github graphql point reserve reached`. Pauses are capped by a retry budget of 10% of batches, last `retry-after` or 60 s + up to 60 s jitter, at most 300 s.

The soak (2026-10-10, ~39k repos, one token, corpus preset): 39,418 / 39,418 items in **20.9 min**, 2,898 points (count 1, discovery 510, hydration 2,387), no warnings, `remaining` never below 3,206 — but two isolated `504`s (~11.2 s, no rate-limit headers) each triggered a full drop-and-pause cycle (window 20 → 10 → 8; batch 29 → 20 → 14, recovering to 26), and the window stayed at 8–10 for the rest of the run, whereas comparable static runs took ~10 min. Verdict (`docs/findings/2026-10-09-adaptive-soak.md`): **keep it off** — "The controller is a seatbelt for driving above 20, not a faster engine." Migration 0015 added the toggle default-off, and the detection ruling of 2026-10-14 repeats it ("Static limiter only; the adaptive controller stays off for v1"). Run 25 later showed a second limitation, since closed by `note_secondary()`: retry-absorbed 403s never reached its drop signal (2.10). API detection never uses it; its pacing lives in the token pool.

## 2.9 Deadlines

`lib/deadlines.py`: `GITCORPUS_REQUEST_DEADLINE_SECONDS` (default 3,600; non-numeric or ≤ 0 falls back to the default) bounds synchronous API requests; the persisted `request_deadline_seconds` setting (60–86,400) binds each run's `Deadline`; `GITCORPUS_CLONE_TIMEOUT_SECONDS` (1,800) bounds each clone/git command. A hung API request answers `503 {"error":"timeout","retry_after":N}`; a run that hits its deadline ends **partial and resumable**, never failed.

## 2.10 The wall era: why the 403 handling looks the way it does

`design/methodology.md` Part III (2026-10-09 → 10-11) is the measured history behind 2.2's secondary-limit rules. An audit (`design/runtime-audit-and-adaptive-control.md`) observed that a 39k-repo Find spent 83% of its 10 minutes in hydration, used ~58% of the hourly points, and projected 4.5–6 minutes at batch 29 / concurrency 32–40 — while warning to "stop at the first unexplained pushback". Production then supplied the pushback:

| Run | Profile | What happened |
|---|---|---|
| 24 | batch 29, C32, adaptive off | **159 × 403** starting 8 s into hydration, each `retry-after: 60` with **no rate-limit headers** (secondary/scraping limit; only ~370 points spent). Mechanism: "a 403 slept only the worker that received it; the other 31 kept knocking" (the octokit #629 anti-pattern). Cancelled at 26%. Discovery at C32 was clean — search queries are light; hydration's five-connection documents are what the heuristic watches |
| 25 | batch 25, C20, adaptive on | 19 × 403 at 28 s, absorbed; the controller **never saw them** because retries inside `request_with_retry` succeeded — "blind, by construction, to the exact failure mode that mattered" |
| 26 | batch 25, C17 | 20 timeout-class responses (11–34 s) in 40 s; token edge unhealthy |
| 27 | batch 25, C17 | 68 × 403 in **synchronized waves** as sleepers woke together |
| 28 | batch 25, C17 | the 403 body named scraping and the Terms of Service; 83 × 403; completed only because every batch happened to recover |

**The hardening** (`a723844`, `4620fb0`, 2026-10-10/11) is exactly what 2.2 and 2.7 describe: a **pool-wide pause** on every 403/429 (`pause_at_least`, extend-only, so no sibling keeps knocking); **multiplicative escalation** 60 → 120 → 240 → 480 s (cap) via the secondary streak; **0–30 s jitter** so sleepers wake desynchronised; **0–1 s jitter** on limiter-denial sleeps; a **15-hit secondary budget per batch pass** that ends the pass partial and resumable instead of grinding the token down; and `note_secondary()` feeding the adaptive controller.

**Evidence it worked**: runs 29 and 30 (2026-10-11), 39,484 and 39,485 repos in **9 m 41 s** and **9 m 08 s** with zero 403s; run 30 used 1,975 requests at batch 20 (exactly 39,485 ÷ 20 — zero retries), ~2,412 points. **The settled single-token operating point**: batch 20, concurrency 17–20 (16 after a storm), discovery 32, adaptive off, and a 30–60+ minute cooldown after any secondary storm (24 h after a scraping-worded flag). Two full 39.5k runs fit one 5,000-point window (runs 29 + 30 left 667). The settings stored when run #166 ran — batch **20**, concurrency **18**, not the preset's 29 / 32 ([01 §1.8](01-runtime-substrate.md)) — are this operating point, and the API detection pool applies the same lessons per identity: at most 3 concurrent requests, a step-down on errors, and a pool-wide brake on any 403/429 ([07 §7.3](07-api-detection.md)).
