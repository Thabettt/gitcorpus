# Searches on the four-token pool — design

Date: 2026-12-06 · Status: draft for approval

## Intent

Searches (find runs) always use the first configured GitHub token. Detection can already
run on a fixed pool of four tokens from four distinct accounts. The six stack corpora are
about to be rebuilt (Rust, Go, JS/TS, C#/.NET, JVM, Python), and the large stacks will need
more GraphQL budget than one token has in an hour. Searches should use the same four-token
pool, chosen by one shared setting, and behave like detection when a token runs low or is
throttled.

## Goals

- One shared setting, "GitHub tokens: single or four-account pool", applies to every API
  run: searches and detections. On this install it stays on the pool (its current value).
- A search on the pool leases a token per request, so the work goes to whichever token has
  budget and room, and a throttled or failing token is set aside while the others continue.
- Up to four times today's single-token throughput when all four tokens are healthy.
- Provenance: each search records its token mode and per-token stats, and every audit row
  names the token that actually sent the request.

## Non-goals

- No other token counts. The mode is single or exactly four (`FIXED_API_TOKEN_COUNT`).
- No change to what a search finds: same filter, same results, same `filter_hash`.
- No change to git (clone) detection, which already rotates identities its own way.
- The analysis page's owner-location refresh (`serve/analysis.py`) keeps using one token.
  It is not a run.

## Anti-goals (would make this a failure even if it works)

- The token mode or token count changes a search's `filter_hash` or its frozen results.
- Detection behaves differently after the refactor: pacing, concurrency, preflight, stats.
- Audit rows attribute requests to the wrong token.
- A search silently falls back to one token when the pool was selected.

## Constraints found in the code

- Every GitHub request goes through `lib/gh_client.request_with_retry(client, ...,
  limiter=, token_id=, on_response=)`. The search path calls it, directly or through
  `fetch_batch`, from `lib/graphql_batch.py`, `discover/graphql_search.py`,
  `discover/pipeline.py` (`count_queries`), `hydrate/repo_client.py`,
  `enrich/trees_first.py` and `serve/runner.py` (owner profiles and related lookups).
- `detect/token_pool.DetectionTokenPool` leases one token per repository scan. It caps each
  token at 3 requests in flight (starting at 2 and ramping up), and spreads each token's
  budget evenly until its reset (`_dispatch_interval`). A single-token search runs up to 10
  hydration requests in flight (`limiter_max_concurrent`) and spends freely. With
  detection's rules, four pooled tokens would run 12 requests in flight, paced to about 1.3
  points/s per token: barely faster than one token today. Concurrency and pacing must
  therefore be set per run kind.
- Audit hooks (`serve/runner._audit_hook`, `discover/pipeline._graphql_audit_hook`) take
  `token_fp` from the `Deps` they were built with, not from the request that was sent.
- The setting is `detect_token_mode` (`single` | `pool4`): a database column with a check
  constraint (`store/models.py`), the environment pin `GITCORPUS_DETECT_TOKEN_MODE`
  (`store/settings.py`), validation (`serve/settings.py`, `serve/settings_spec.py`), and the
  Settings page cards (`templates/settings.html`).
- Measured on search #176 (Rust, 52,927 matches): 2,653 hydration requests in 620 s at about
  4.3 per second, 10 in flight, 2,437 GraphQL points. One token's in-flight limit bound the
  speed, not its budget.

## Approaches considered

- **A. Lease a token per request from a shared pool (chosen).** Generalize detection's pool
  and lease per request attempt inside `request_with_retry`. This gives the same pacing,
  preflight, backoff and stats as detection, and routes work dynamically. Cost: it touches
  the shared request path, so detection needs regression tests.
- **B. Split each search four ways.** Four copies of the single-token code, each with a
  quarter of the pages, batches and owners. Only `serve/runner.py` changes, but the split is
  fixed. A token that is low on budget or throttled stalls its quarter, which then sets the
  end time. Rejected for reliability and for back-to-back searches with unequal budgets.
- **C. Rotate tokens in turn.** Blind to budgets and throttling. Rejected.

The user chose A for reliability and speed.

## Design

### 1. A general pool in `lib/token_pool.py`

Move the lease machinery out of `detect/token_pool.py` into `lib/token_pool.py`: `_Slot`,
`_Budget`, `TokenLease`, lease, observe, preflight, stats, close, and the
`TokenPoolConfigurationError` / `TokenPoolExhausted` / `TokenPoolRetryExhausted`
exceptions. Behaviour is governed by a `PoolPolicy`:

| Field | Detection (unchanged values) | Search |
|---|---|---|
| `cost` per lease (core, graphql) | `cost_profile(channels, file_core_calls)` per repository | (0, 1) per GraphQL request; (1, 0) per REST request (see §3) |
| `initial_concurrency` / `max_concurrency` per token | 2 / 3 | `limiter_max_concurrent` / `limiter_max_concurrent` (10 by default) |
| `ramp_after` successes | 40 | 40 (only matters after a step-down) |
| `pacing` | `"even"`: spread budget until reset (today's `_dispatch_interval`) | `"burst"`: no dispatch interval while `remaining > reserve + cost`; at the reserve, wait for the reset |
| `reserve` | 400 | 400 |

One more policy field, `throttle_403`: detection keeps `"any"` (today: every 403 counts as
a secondary-limit hit). Search uses `"rate_limit_only"`: a 403 counts as throttling only
when it has a `retry-after` header, `x-ratelimit-remaining: 0`, or a body that mentions a
rate limit. Hydration's REST fallback meets ordinary 403s (blocked or access-restricted
repositories), and treating those as throttling would cool down healthy tokens and retry
the same repository on all four.

The shared Redis `BucketLimiter` is built with `max_concurrent` equal to the policy's
per-token maximum. Its in-flight counts are keyed by fingerprint across processes, so a
search and a detection running at the same time on the same tokens share those limits. The
run deadline is bound once on the shared limiter.

Unchanged for both: 401 disables a token; 403/429 drops that token to one in flight, cools it
down by `retry-after` (default 60 s) and sets the shared brake; 5xx steps its limit down by
one. Preflight checks `/user` and a GraphQL `rateLimit` query for each token and requires
four distinct logins.

`detect/token_pool.py` keeps its public names (`DetectionTokenPool`, `cost_profile`,
`TOKEN_MODE_*`, `FIXED_API_TOKEN_COUNT`, `token_mode_error`) as thin wrappers over the
general pool with the detection policy, so `detect/orchestrator.py` and `serve/detect.py`
don't change.

### 2. A credential source for the request path

Add a small protocol in `lib/token_pool.py`:

- `CredentialSource.lease(cost, exclude) -> context manager yielding Deps`, plus
  `observe(token_fp, response, phase)`.
- `SingleCredential(deps)`: leases always return the same `Deps` and `observe` does nothing.
  This is exactly today's behaviour.
- `TokenPool` implements the same protocol.

`request_with_retry` gains an optional `credentials: CredentialSource`. When it is given
(and `client`/`token_id` are not), each attempt leases a token, acquires the `BucketLimiter`
under that token's fingerprint, sends with that token's client, calls `observe`, and releases
the lease. After a 403/429 the next attempt excludes the token that was refused. When every
token is excluded, it waits on the pool rather than failing, the same as detection's lease
loop. The `client=`/`token_id=` form stays, so detection's channels keep calling it as they
do now.

The search call sites listed under Constraints take `credentials` instead of
`client`/`limiter`/`token_id`. `fetch_batch` passes it through to its per-batch POST. The
REST fallbacks in `hydrate/tail.py` lease the same way.

### 3. Costs per request

GraphQL search pages and hydration batches each cost about 1 point (#176: 2,650 points over
2,653 requests). Lease cost is therefore graphql 1 for GraphQL calls and core 1 for REST
calls. `request_with_retry` decides from the URL, using the existing `resource_for_url`.

### 4. Concurrency of the search phases

On the pool, `fetch_batch` runs with `concurrency = pool.worker_limit` (40 with the
defaults), and the pool's per-token limits gate the actual dispatch. The adaptive window
controller stays off on the pool, because the pool adapts per token (it was already off in
#176). Discovery keeps `discovery_concurrency` (32), likewise gated by the pool.

### 5. Audit attribution

Audit hooks derive `token_fp` from the request that was sent:
`token_fingerprint(<Authorization bearer value>)`, falling back to the bound fingerprint
when there is no request. This is correct for single-token and pooled runs alike. The
points ledger is unchanged.

### 6. The shared setting

- Rename `detect_token_mode` to `api_token_mode` everywhere. A migration (`0028_...`)
  renames the column and its check constraint, keeping the stored value (this install has
  `pool4`).
- Environment pin: `GITCORPUS_API_TOKEN_MODE`. `GITCORPUS_DETECT_TOKEN_MODE` is still read
  as a deprecated alias, and the Settings page says so when it is the one in effect.
- Settings page: the section "API detection credentials" becomes "GitHub tokens", and its
  text says the choice applies to searches and detections. The cards and readiness badges
  are unchanged.
- New search page: one line under the submit button, for example "Uses the four-account
  pool · change in Settings". If the pool is selected but not ready, show the same warning
  as the Settings page and disable the submit button.
- Code default for a fresh install stays `single`, because the pool refuses to start
  without four tokens. On this install the stored value is already `pool4`.

### 7. Running a search on the pool

`serve/runner` builds the run's credentials from the setting:

- `single`: `SingleCredential(build_deps(...))`, as today.
- `pool4`: the general pool with the search policy, one `Deps` per token sharing one
  Redis-backed `BucketLimiter`, then preflight. A preflight failure fails the run before
  any search request, with the pool's message. There is no fallback to one token.

The pool's stats go into the run's `result_summary["token_pool"]` (mode, reserve, per-token
fingerprint, dispatches, responses, secondary and transient hits, remaining budgets),
updated during the run the way detection does it. The run page's "Timestamps and query"
disclosure shows "tokens: single" or "tokens: four-account pool", with the four
fingerprints.

The token mode is recorded only as provenance. `filter_hash` and `filter_spec` are
unchanged, so "Search again" and replays keep their identity.

## Testing

- Pool unit tests, extending the existing detection pool tests: "burst" pacing dispatches
  without an interval above the reserve and waits for the reset at the reserve; "even"
  pacing is unchanged; per-policy concurrency limits; 403 moves the next attempt to another
  token.
- `request_with_retry` with `credentials`: leases per attempt, excludes the refused token on
  retry, releases on every path (success, error, cancellation), and observes every response.
- Search runner, against recorded responses: a pooled search spreads requests over four
  fingerprints, gets the same results and `filter_hash` as a single-token search, and
  records `token_pool` stats. A preflight failure (duplicate account) fails before any
  search request.
- Audit rows carry the sending token's fingerprint.
- Settings: migration up and down, the deprecated environment alias, the page text, and the
  New search line and disabled state.
- Detection regression: the existing detection pool and orchestrator tests pass unchanged.
  The pool's stats shape for detection is unchanged.
- The full suite, lint, and golden snapshots regenerated only where the page text changes.

## Left to the builder

- The exact module split (`lib/token_pool.py` versus a small package) and the names, as long
  as `detect/token_pool`'s public names keep working.
- How the run's pool stats are throttled when written during the run (detection writes on
  a reporter interval; reuse it).
- Whether `count_queries`' probe concurrency needs its own cap on the pool.

## Calls made by Claude (check these)

- Search policy: 10 per token in flight (today's single-token search level) and "burst"
  pacing down to the 400-point reserve.
- A fresh install defaults to `single`; this install keeps `pool4`.
- `GITCORPUS_DETECT_TOKEN_MODE` stays as a deprecated alias rather than being removed.
- The analysis page's owner refresh stays on one token.
- Searches count a 403 as throttling only when GitHub signals a rate limit; detection keeps
  counting every 403, so its behaviour doesn't change.
