# Searches on the four-token pool: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Searches run on detection's four-account token pool, chosen by one shared
`api_token_mode` setting, leasing a token per request attempt.

**Architecture:** Detection's pool moves to `lib/token_pool.py`, where a `PoolPolicy` sets
concurrency, pacing and 403 handling per run kind. `request_with_retry` accepts a
`CredentialSource` in place of an `httpx.Client` and leases a token for each attempt.
Because every search request already goes through `request_with_retry` and passes `client`
straight down, the intermediate call sites don't change: the runner hands a pool to
`Deps.client`.

**Tech Stack:** Python 3.12, httpx, SQLAlchemy and Alembic (Postgres), Redis
`BucketLimiter`, FastAPI with Jinja templates, pytest and ruff.

**Spec:** `docs/superpowers/specs/2026-12-06-search-token-pool-design.md`

**Refinement of spec §2 (same intent, smaller diff):** call sites keep their `client`
parameter. `request_with_retry` recognizes a `CredentialSource` passed as `client`, and
ignores `token_id` in that case. Only `request_with_retry`, the runner and the `Deps` type
annotation change in the request path.

## Global Constraints

- Mode values are `"single"` and `"pool4"`. The pool takes exactly `FIXED_API_TOKEN_COUNT`
  (4) tokens from four distinct accounts (preflight).
- `filter_hash` and `filter_spec` never include the token mode.
- Detection behaviour is unchanged: policy 2→3 per token, `"even"` pacing, `throttle_403="any"`,
  reserve 400, ramp after 40 successes, and the same stats shape.
- Search policy: per-token initial = max = `settings.limiter_max_concurrent` (default 10),
  `"burst"` pacing, `throttle_403="rate_limit_only"`, reserve 400, ramp after 40.
- Lease cost: graphql 1 for GraphQL URLs, core 1 for REST URLs (`resource_for_url`).
- No silent fallback: `pool4` with a failed preflight fails the run before any search
  request.
- Setting renamed `detect_token_mode` → `api_token_mode`. Environment variable
  `GITCORPUS_API_TOKEN_MODE`, with `GITCORPUS_DETECT_TOKEN_MODE` read as a deprecated
  alias. Code default `"single"`. The migration keeps the stored value.
- Settings section heading: "GitHub tokens".
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. No pushes.

## Review Focus

1. A non-rate-limit 403 (blocked repository) during a pooled search: return it to the
   caller like today, without cooling down the token or retrying on the other three
   (Task 2, `test_pooled_plain_403_is_returned_without_rotation`).
2. All four tokens throttled at once: the attempt waits for the earliest cooldown instead of
   raising, and cancellation still interrupts the wait (Task 2,
   `test_pooled_waits_when_every_token_is_excluded`).
3. A token revoked mid-search (401): it is disabled and the search continues on three
   (Task 1, `test_401_disables_one_slot_and_others_keep_serving`).
4. A lease always released, including when the request raises a `TransportError` or the run
   is cancelled (Task 2, `test_pooled_lease_released_on_transport_error`).
5. A search started while the pool is selected but only one token is configured: it fails
   with the pool's message, and the New search button says why (Tasks 5 and 6).

---

### Task 1: General token pool with per-run-kind policy

**Files:**
- Create: `src/lib/token_pool.py`
- Modify: `src/detect/token_pool.py` (becomes wrappers over the general pool)
- Test: `tests/unit/test_token_pool.py` (new); `tests/unit/test_detect_token_pool.py` must pass unchanged

**Interfaces:**
- Produces:
  - `PoolPolicy(initial_concurrency: int, max_concurrency: int, pacing: Literal["even","burst"], throttle_403: Literal["any","rate_limit_only"], reserve: int = 400, ramp_after: int = 40)`.
  - `DETECTION_POLICY`, and `search_policy(per_token: int) -> PoolPolicy`.
  - `class TokenPool(deps: Sequence[Deps], policy: PoolPolicy, *, clock=time.monotonic, wall_clock=time.time)` with:
    - `lease(*, cost: tuple[float, float], exclude: frozenset[str] = frozenset()) -> TokenLease`, where cost is (core, graphql);
    - `observe(token_fp, response, phase)`;
    - `preflight()`;
    - `stats() -> dict`;
    - `close()`;
    - `worker_limit` and `primary` properties.
  - `class CredentialSource(Protocol)` with `lease(*, cost, exclude) -> AbstractContextManager[Deps]`, `observe(token_fp, response, phase) -> None` and `close() -> None`. `TokenPool` satisfies it.
  - `SingleCredential(deps: Deps)`: `lease` yields `deps`; `observe` is a no-op.
  - The exceptions `TokenPoolConfigurationError`, `TokenPoolExhausted` and `TokenPoolRetryExhausted` move here and are re-exported from `detect/token_pool`.
  - `DetectionTokenPool(deps, channels, *, max_concurrency, clock, wall_clock, file_core_calls)`: a subclass or thin wrapper that keeps today's signature, leases with the per-repository `cost_profile`, and keeps today's `stats()` keys (`tokens`, `reserve`, `global_cooldown_seconds`, `profile`, `accounts[...]`).

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_token_pool.py`, using fake `Deps` and responses (copy the fixtures in `test_detect_token_pool.py`):
  - `test_burst_pacing_dispatches_without_interval_above_reserve`: graphql remaining 4,000, reset in 3,600 s. Ten leases at cost (0, 1) all succeed at the same clock instant.
  - `test_burst_pacing_waits_for_reset_at_reserve`: remaining 400, reset in 30 s. `lease()` blocks until the fake clock passes the reset (drive it with an injected clock and `_LEASE_POLL_SECONDS`).
  - `test_even_pacing_unchanged`: `DETECTION_POLICY` with the same budget gives `next_dispatch_at` intervals equal to today's `_resource_interval(cost, budget)`.
  - `test_search_policy_allows_ten_in_flight_per_token`: `search_policy(10)` with four deps gives `worker_limit == 40`. The eleventh concurrent lease on a token goes to another token.
  - `test_rate_limit_only_ignores_plain_403`: a 403 without `retry-after`, without `x-ratelimit-remaining: 0` and without a "rate limit" body leaves `secondary_hits == 0`, `cooldown_until == 0`, and `active_limit` unchanged.
  - `test_rate_limit_only_counts_signalled_403`: a 403 with `retry-after: 30` sets the cooldown and `secondary_hits == 1`.
  - `test_401_disables_one_slot_and_others_keep_serving`.
  - `test_single_credential_yields_same_deps_and_ignores_observe`.

- [ ] **Step 2: Run the new tests and confirm they fail**

  Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_token_pool.py -q`. Expected: import errors (module missing).

- [ ] **Step 3: Implement `src/lib/token_pool.py`.** Move `_Slot`, `_Budget`, `TokenLease`, lease, observe, preflight, close and the helpers from `detect/token_pool.py` unchanged, then parametrize:
  - initial and max concurrency from the policy;
  - `_dispatch_interval` returns 0 under `"burst"`;
  - `_available_at` uses `policy.reserve` and the lease's `cost` instead of the fixed profile;
  - the 403 branch in `observe` applies only when `policy.throttle_403 == "any"`, or when the response carries a rate-limit signal (`retry-after`, `x-ratelimit-remaining == "0"`, or "rate limit" in the body message, case-insensitive).

  The cost moves from the constructor to `lease()`, and each slot stores the last lease cost for `_available_at`. Preflight error text stays the same.

- [ ] **Step 4: Rewrite `src/detect/token_pool.py`** as `DetectionTokenPool(TokenPool)`. Its constructor builds the profile with `cost_profile(...)` and calls `super().__init__(deps, replace(DETECTION_POLICY, max_concurrency=per_token))`. `lease(exclude=...)` calls `super().lease(cost=(profile.core, profile.graphql), exclude=...)`. `stats()` adds `"profile"`. Keep `FIXED_API_TOKEN_COUNT`, `TOKEN_MODE_*`, `TOKEN_MODES`, `token_mode_error`, `cost_profile` and `DetectionCostProfile` importable from `detect.token_pool`.

- [ ] **Step 5: Run the tests**

  Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_token_pool.py tests/unit/test_detect_token_pool.py tests/unit/test_detection_pool_builder.py -q`. Expected: all pass, with no edits to the two detection test files.

- [ ] **Step 6: Commit**: `refactor(pool): general token pool with per-run-kind policy`.

### Task 2: Per-attempt leasing in `request_with_retry`

**Files:**
- Modify: `src/lib/gh_client.py` (`request_with_retry`, lines 193–330)
- Modify: `src/discover/pipeline.py:37` (`Deps.client: httpx.Client | CredentialSource`)
- Test: `tests/unit/test_gh_client.py`

**Interfaces:**
- Consumes: `CredentialSource` and `TokenPool` from Task 1.
- Produces: `request_with_retry(client: httpx.Client | CredentialSource, ...)`. With a source, `token_id` may be `None` even when a limiter is set.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_gh_client.py`, using a `TokenPool` of four fake clients built on `httpx.MockTransport`:
  - `test_pooled_request_leases_per_attempt_and_observes`: one 200. Exactly one lease; `observe` is called once with that token's fingerprint; `active` is back to 0.
  - `test_pooled_retry_after_403_moves_to_another_token`: the first transport answers 403 with `retry-after: 1`, the second answers 200. The two attempts use different fingerprints, and there is no sleep before the second attempt (assert on the injected `sleep`).
  - `test_pooled_plain_403_is_returned_without_rotation`: a 403 that `classify` doesn't retry is returned after one attempt.
  - `test_pooled_waits_when_every_token_is_excluded`: all four answer 429 with `retry-after: 2`. The fifth attempt waits through `lease` (fake clock), not `ThrottledError`. `max_attempts=6`.
  - `test_pooled_lease_released_on_transport_error`: a transport raises `httpx.ConnectError` and the lease is released.
  - `test_pooled_limiter_keyed_by_leased_fingerprint`: a fake `BucketLimiter` records the keys `acquire` and `release` receive, and they equal the leased fingerprint.

- [ ] **Step 2: Run the tests and confirm they fail.** Expected: `AttributeError` or the wrong fingerprint.

- [ ] **Step 3: Implement.** At the top of the loop, when `client` is a `CredentialSource`:
  - lease with `cost = (0.0, 1.0) if resource == "graphql" else (1.0, 0.0)` and `exclude=refused`;
  - set `active_client = lease.deps.client` and `limiter_key = lease.deps.token_fp`;
  - release the lease in a `finally` around the send.

  After `on_response`, call `client.observe(limiter_key, response, "request")`. On a retryable 403/429, add `limiter_key` to `refused` and skip the secondary-pause sleep unless every fingerprint is already refused. Clear `refused` after a success. For a plain `httpx.Client`, keep today's path byte for byte, including the `token_id` check.

- [ ] **Step 4: Run** `pytest tests/unit/test_gh_client.py tests/unit/test_token_pool.py -q`. Expected: pass.

- [ ] **Step 5: Commit**: `feat(gh_client): lease a pooled token per request attempt`.

### Task 3: Audit rows name the token that sent the request

**Files:**
- Modify: `src/lib/audit.py` (add `sender_fingerprint(response, fallback: str) -> str`)
- Modify: `src/serve/runner.py:169-195` (`_audit_hook`) and `src/discover/pipeline.py:116-135` (`_graphql_audit_hook`)
- Test: `tests/unit/test_audit.py` (or the existing audit test file)

**Interfaces:**
- Produces: `sender_fingerprint(response: httpx.Response, fallback: str) -> str`. It returns `token_fingerprint(<bearer value>)` when `response.request` has an `Authorization: Bearer …` header, and `fallback` otherwise.

- [ ] **Step 1: Write the failing tests:**
  - `test_sender_fingerprint_reads_bearer_header`;
  - `test_sender_fingerprint_falls_back_without_request`;
  - `test_runner_audit_hook_uses_sender_fingerprint`: a hook built with `deps.token_fp="aaa"` given a response sent with token B records `token_fingerprint(B)`.
- [ ] **Step 2: Run the tests and confirm they fail.**
- [ ] **Step 3: Implement** the helper and use it in both hooks in place of `deps.token_fp`.
- [ ] **Step 4: Run** the audit tests plus `tests/integration/test_runner.py -q`. Expected: pass.
- [ ] **Step 5: Commit**: `fix(audit): attribute each response to the token that sent it`.

### Task 4: One shared `api_token_mode` setting

**Files:**
- Create: `migrations/versions/0028_api_token_mode.py` (rename the column `detect_token_mode` → `api_token_mode`, and the check constraint `app_settings_detect_token_mode` → `app_settings_api_token_mode`; the downgrade reverses both)
- Modify: `src/store/models.py:431,460`, `src/store/settings.py:26,30,48`, `src/serve/settings.py:159-166`, `src/serve/settings_spec.py:17`, `src/serve/detect.py:295-330`, `src/serve/templates/settings.html:25-62`
- Test: `tests/integration/test_models_migrations.py`, `tests/unit/test_run_settings.py`, `tests/unit/test_settings_spec.py`, `tests/contract/test_settings.py`, `tests/unit/test_detect_runner.py`, `tests/contract/test_detect_routes.py`

**Interfaces:**
- Produces: `RunSettings.api_token_mode: str` (default `"single"`); environment map entry `"api_token_mode": "GITCORPUS_API_TOKEN_MODE"`; `store.settings.DEPRECATED_ENV_ALIASES = {"api_token_mode": "GITCORPUS_DETECT_TOKEN_MODE"}`, read only when the new variable is unset; and `pinned_by(field) -> str | None`, returning the variable name that pins a field.

- [ ] **Step 1: Update the existing tests** to the new name (a mechanical rename across the six test files above), and add:
  - `test_migration_0028_keeps_stored_mode`: insert `pool4` at 0027, upgrade, read `api_token_mode == "pool4"`, then downgrade and read `detect_token_mode == "pool4"`;
  - `test_deprecated_env_alias_pins_mode`: with `GITCORPUS_DETECT_TOKEN_MODE=pool4` only, the effective mode is `pool4` and the pinning variable is `GITCORPUS_DETECT_TOKEN_MODE`;
  - `test_new_env_wins_over_alias`;
  - `test_settings_page_heading_and_scope`: the page has `<h2>GitHub tokens</h2>` and the sentence "applies to searches and detections".
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement** the migration and the rename. The page's pinned notice names whichever variable `pinned_by` returns, and says when it is the deprecated one. Change the section text to: "Choose whether searches and detections use the first available token or the fixed four-account pool. The choice applies to searches and detections. Token values stay in the environment and are never displayed or stored."
- [ ] **Step 4: Run** the six test files. Expected: pass.
- [ ] **Step 5: Commit**: `feat(settings): one shared api_token_mode for searches and detections`.

### Task 5: Searches run on the selected credentials

**Files:**
- Create: `src/serve/search_credentials.py`
- Modify: `src/serve/app.py:405-428` (`runner_for`), `src/serve/runner.py` (`RunnerConfig`, `_hydrate` at 250–285, the payload's `result_summary`)
- Test: `tests/integration/test_runner.py`, `tests/unit/test_search_credentials.py` (new)

**Interfaces:**
- Consumes: Task 1 (`TokenPool`, `search_policy`, `SingleCredential`), Task 2, Task 4 (`api_token_mode`).
- Produces:
  - `build_search_deps(engine, settings: RunSettings, *, tokens: list[str] | None = None) -> tuple[Deps, TokenPool | None]`.
    - `single`: `build_deps(...)` and `None`.
    - `pool4`: checks `token_mode_error`, then builds four `Deps` sharing one `BucketLimiter(redis, max_concurrent=per_token)` and one `AuditBuffer`, runs `TokenPool(..., search_policy(per_token))` and `preflight()`, and returns `Deps(client=pool, limiter=shared, token_fp="pool4", engine, redis, audit_buffer)`.
    - `per_token = settings.limiter_max_concurrent`.
  - A `RunnerConfig.pool: TokenPool | None` field.

- [ ] **Step 1: Write the failing tests:**
  - `test_build_search_deps_single_matches_today`: same client type and fingerprint of the first token.
  - `test_build_search_deps_pool_requires_four_tokens`: `ValueError` carrying `token_mode_error`'s text when there are 1 to 3 tokens.
  - `test_pool_preflight_duplicate_account_fails_before_search`: four tokens, two logins identical. `run` fails with "the four GitHub tokens must belong to four distinct accounts", and no `/graphql` search request was sent (MockTransport records).
  - `test_pooled_search_spreads_requests_and_keeps_results`: the same recorded fixture run single and pooled gives identical `RunPayload.items` and the same `filter_hash`. The pooled audit rows carry four distinct fingerprints. `result_summary["token_pool"]["accounts"]` has 4 entries.
  - `test_pooled_hydration_concurrency_is_worker_limit`: `fetch_batch` receives `concurrency == 40` and `adaptive is None`.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement.**
  - In `runner_for`, call `build_search_deps`, set `config.pool`, and in `finally` call `pool.close()` (or `deps.client.close()` for single).
  - In `_hydrate`, when `cfg.pool` is set, use `concurrency=cfg.pool.worker_limit` and `adaptive=None`.
  - Put `pool.stats()` (plus `"mode": "pool4"`, or `{"mode": "single"}`) in the payload's `result_summary["token_pool"]`.
  - Write interim stats on the existing progress reporter, at most every 5 s, through `ProgressReporter.update`'s counters path. Alternatively add a `result_summary` update guarded by `status == "running"`, copying `serve/detect._persist_detection_pool_stats`.
- [ ] **Step 4: Run** `pytest tests/unit/test_search_credentials.py tests/integration/test_runner.py -q`. Expected: pass.
- [ ] **Step 5: Commit**: `feat(search): run searches on the selected token mode`.

### Task 6: Show the token mode on the New search and run pages

**Files:**
- Modify: `src/serve/templates/filters.html` (the submit area), `src/serve/templates/run_detail.html` (the `#run-timestamps` block), and the page handlers in `src/serve/pages.py` that render them (pass `token_mode`, `pool4_ready`, and `token_pool` from `result_summary`)
- Test: `tests/contract/test_filter_form.py`, `tests/contract/test_run_detail.py`; golden snapshots regenerated with `UPDATE_GOLDEN=1`

- [ ] **Step 1: Write the failing tests:**
  - `test_new_search_shows_pool_line`: with mode `pool4` and four tokens, the page contains "Uses the four-account pool" and a link to `/settings`.
  - `test_new_search_disabled_when_pool_not_ready`: with `pool4` and one token, the submit button has `disabled` and the page shows "exactly four tokens are required".
  - `test_run_page_shows_token_mode`: a run whose `result_summary` has `token_pool.mode == "pool4"` shows `tokens four-account pool` and the four fingerprints in `#run-timestamps`. A run without it shows `tokens single`.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement** the line under the submit button ("Uses the four-account pool · change in Settings" or "Uses one token · change in Settings"), the disabled state with the Settings page's warning text, and `<span id="run-tokens" data-field="tokens">tokens …</span>` in `.run-meta`.
- [ ] **Step 4: Run** the two contract files, then `UPDATE_GOLDEN=1 pytest tests/golden -q` and `pytest tests/golden -q`. Expected: pass. `git status` shows only the snapshots for pages you changed.
- [ ] **Step 5: Commit**: `feat(ui): show the token mode on New search and run pages`.

### Task 7: Full verification

- [ ] **Step 1:** `.venv/Scripts/python.exe -m ruff check src tests`. Expected: `All checks passed!`
- [ ] **Step 2:** `pytest tests/unit`, then `tests/integration tests/golden`, then `tests/contract`, run separately, each with `-p no:cacheprovider -W ignore -rfE`. Expected: 0 failed in each.
- [ ] **Step 3:** Restart the dashboard (`./restart`), open Settings and confirm "GitHub tokens" shows the pool selected and 4 of 4 ready. Run a small search (for example `created:>=2026-12-01 language:rust`, 4+ stars) and confirm:
  - its run page shows "tokens four-account pool";
  - `result_summary.token_pool.accounts` has four entries with dispatches above 0;
  - `filter_hash` matches the same filter run earlier.
- [ ] **Step 4:** Report the timings of a Rust-sized replay (#176's filter) against #176's 12 m 57 s, if the user wants that run.
