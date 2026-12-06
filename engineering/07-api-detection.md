# 07 — API detection: the engine run #166 used

[← index](README.md) · [← 06 Trace packs](06-trace-packs.md) · [08 Git & hybrid detection →](08-git-hybrid-detection.md)

API detection (`source: "api"`, the default) asks GitHub's REST and GraphQL APIs, repo by repo, for the evidence a trace pack's rules can match. It is the only method that sees `issue` evidence and the only one whose PR window carries comments and reviews; it is also the one that costs quota. This part follows run #166 through it.

## 7.1 The detect spec (`serve/detect_spec.py`)

A detect run's `filter_spec` is a *detect spec*. `parse_detect_spec` validates every field and raises `DetectSpecError(errors, hints)` with all problems at once:

| Field | Rule | Run #166 |
|---|---|---|
| `kind` | must be `"detect"` | `"detect"` |
| `source_run_id` | positive int (bools rejected explicitly — `isinstance(True, int)` is true in Python) | `87` |
| `pack_version` | non-empty string | `"2026-11-15"` |
| `agents` | `null` (= all) or non-empty list of non-empty strings → `frozenset` | `null` → summary says `"agents_selected": "all"` |
| `channels` | non-empty subset of `DETECTION_CHANNELS` | all 8 request channels: `file, author, branch, label, bot, commit_trailer, pr_metadata, issue` |
| `limit` | `null` or positive int (top-N by stars) | `null` |
| `windows.{commits,prs,issues}` | each int 1–1,000, default 100 (`DEFAULT_WINDOWS`) | 100 / 100 / 100 |
| `source` | `api` (default) / `git` / `hybrid` | `"api"` |
| `clone.depth` / `clone.keep` | 1–5,000 (default 100) / bool (default false) | `{depth: 100, keep: false}` (recorded, unused by API) |
| `scan_mode` | `full` (default) / `fast`; **`fast` is rejected unless `source == "api"`** with the hint "Clone detection reads files locally at no API cost; use full mode." | `"fast"` |

`detect_spec_to_dict` re-serialises canonically: channels in `CHANNELS` order (not input order), agents sorted, `version: 1`. **`scan_mode` is written only when it is `fast`** — "Omitted for full mode so existing specs (and their filter hashes) are unchanged." That one conditional preserved the identity (`filter_hash`) of every detection run created before fast mode existed. Run #166's hash `a3a3022e…c137a0` therefore covers the `scan_mode: "fast"` key.

## 7.2 Building the runner (`serve/detect.py:248 build_detect_runner`)

On every detect run:

1. `parse_detect_spec(spec_doc)`; `load_run_settings(engine)`; `load_frozen(engine, spec.pack_version)` ([06](06-trace-packs.md)).
2. **Channels are intersected with the pack's own channels**: `spec.channels & frozenset(pack.channels())` — "A run only ever executes channels its own pack can feed, even when the stored spec predates per-pack channel validation." (A resumed v1-pack spec asking for `hidden_ref` would otherwise call a collector with no rules.)
3. Branch on `source`:
   - `git` / `hybrid` → `run_git_detection(...)` with `GitScanConfig(depth, keep, timeout=clone_timeout_seconds(), workers=settings.detect_concurrency, processes=4, scan_root=detect_clone_root(), pr_gate_permits=pr_gate_permits_from_env())`. Hybrid additionally builds one `Deps` per configured token (at most 4) for the PR-metadata sidecar and raises "hybrid detection needs a GitHub token for PR metadata" if none. ([08](08-git-hybrid-detection.md).)
   - `api` → `token_mode_error(settings.detect_token_mode, len(tokens))` first (single needs ≥1 token; pool4 needs *exactly* 4). Then:
     - **`single`**: one `build_deps(engine, max_concurrent=limiter_max_concurrent)`; `DetectConfig(deadline_seconds=request_deadline_seconds, concurrency=min(detect_concurrency, limiter_max_concurrent))`.
     - **`pool4`** (run #166): `_build_detection_token_pool(...)`, `token_pool.preflight()`, then `run_detection(token_pool.primary, ..., config=DetectConfig(concurrency=min(detect_concurrency, token_pool.worker_limit), pool_stats_reporter=...), token_pool=token_pool)`; `token_pool.close()` in `finally`.
4. After the scan: `_annotate_payload_countries(engine, payload)` resolves owner countries from *stored* location/blog signals only ("nothing is guessed") so a fresh detection reports countries without a manual backfill. A failure here appends a warning and never fails the run.

## 7.3 The four-account token pool (`detect/token_pool.py`)

**Why it exists.** One token's 5,000 REST calls and 5,000 GraphQL points per hour cap a 17,757-repo, 8-channel API detection at ~21 hours (106,542 GraphQL points ÷ 5,000 per hour). The project's own rule (README, "Being a good citizen") is never to share tokens across accounts to evade limits; four *owned/authorized* accounts, each with its own budget, is the sanctioned way to get 4× throughput. The pool turns that into engineering guarantees: four distinct identities, independent pacing per identity, a reserve that is never spent, and a shared brake.

**Construction** (`_build_detection_token_pool`, `serve/detect.py:192`):
- Exactly `FIXED_API_TOKEN_COUNT = 4` tokens or `ValueError`.
- One shared Redis (`_redis_or_fake()`), one `BucketLimiter(max_concurrent=per_token_concurrency)` keyed per fingerprint, one shared `AuditBuffer(engine)`.
- `per_token_concurrency = max(1, min(limiter_max_concurrent, 3))`. Run #166: `min(18, 3) = 3`.
- One `Deps` per token: its own `httpx.Client` (`create_client(token)`), its own `token_fp = sha256(token)[:12]`.
- On any construction error, already-created clients are closed.

**Preflight** (`DetectionTokenPool.preflight`): for each slot, `GET /user` (must be 200 with a non-empty `login`) and a GraphQL `{ viewer { login } rateLimit { cost limit used remaining resetAt } }` (must be 200 with no `errors`), each with `max_attempts=3`. Then `len(set(logins.casefold())) == 4` or `TokenPoolConfigurationError("the four GitHub tokens must belong to four distinct accounts")`. The constructor already rejected duplicate *fingerprints*; preflight rejects four different tokens of the *same account*. Preflight responses are observed (budgets seeded) but **do not count towards the success ramp** (`phase != "preflight"`).

**Cost profile** (`cost_profile`): per-repo budget units used for pacing.

```
core    = file_core_calls          if "file" selected   (file_rest_calls: 3.0, or 8.5 for v2 full scan)
graphql = 1.0 if any of {author, commit_trailer, bot}   (one history query)
        + 3.0 if any of {branch, label, pr_metadata}    (one PR query, ~3 points with comments/reviews/commits)
        + 2.0 if issue                                   (one issue query)
```

Run #166 recorded `"profile": {"core": 3.0, "graphql": 6.0}`: v2 pack + `fast` → 3.0 core; all GraphQL groups → 6.0.

**Slots.** Each `_Slot` carries `active`, `active_limit` (starts at `INITIAL_PER_TOKEN_CONCURRENCY = 2`, capped by `max_concurrency`), `next_dispatch_at`, `cooldown_until`, `success_streak`, counters (`responses`, `secondary_hits`, `transient_hits`, `dispatches`), `disabled`, and two `_Budget(remaining, reset_at)` for core and graphql.

**Leasing** (`lease(exclude=...)`): under a `threading.Condition`, every non-disabled, non-excluded slot computes `available_at = max(now, next_dispatch_at, cooldown_until, global_cooldown_until)`, then for each resource whose budget is known and `remaining <= TOKEN_RESERVE (400) + cost`, pushes availability to that budget's reset (or 60 s if the reset is unknown). Ready slots (`active < active_limit` and available) are ranked by `(active/active_limit, dispatches, index)` — least-loaded first, then least-used, then stable — so load spreads evenly. Dispatch spacing: `next_dispatch_at = max(now, next_dispatch_at) + interval`, where `interval = max over resources of cost / rate`, and `rate = (remaining − 400) / seconds_to_reset` when known, else `(5000 − 400)/3600 ≈ 1.28 units/s`. In other words each identity *paces itself to spend exactly its usable budget by the reset*, never the reserve. If nothing is ready it waits on the condition for `min(0.25 s, next_ready − now)`. If no slot remains because all were excluded → `TokenPoolRetryExhausted`; if all are disabled → `TokenPoolExhausted`.

**Observing responses** (`observe`): every response from every channel is routed here (the orchestrator passes `token_pool.observe` as the `ResponseObserver`):
- Budgets update from `x-ratelimit-remaining`/`-reset`, and for GraphQL also from the body's `rateLimit { remaining resetAt }`.
- `401` → slot **disabled** for the rest of the run, `active_limit = 1`.
- `403/429` → `secondary_hits += 1`, `active_limit = 1`, `cooldown_until = now + retry_after(or 60) + slot.index` (the index staggers the four identities so they don't all resume in the same instant), and **`global_cooldown_until = now + wait` — a pool-wide brake**: a secondary limit on one identity pauses all four, because secondary limits are about the client's behaviour, not one token.
- `500/502/503/504` → `transient_hits += 1`, `active_limit -= 1` (floor 1).
- `2xx` (not preflight, no GraphQL `errors`) → `success_streak += 1`; every `_SUCCESS_RAMP_RESPONSES = 40` clean responses raises `active_limit` by one up to `max_concurrency` (3). That is the "starts at two, ramps to three" behaviour in the README.

**Run #166's pool, at the end** (`result_summary.token_pool`):

| fingerprint | dispatches | responses | transient hits | secondary hits | active_limit | core left | graphql left |
|---|---|---|---|---|---|---|---|
| `324662332ca6` | 4,645 | 25,530 | 21 | 0 | 3 | 4,007 | 3,604 |
| `7258e26b9099` | 4,714 | 26,020 | 42 | 0 | 3 | 3,891 | 3,443 |
| `d6d7c77be3af` | 4,750 | 24,698 | 46 | 0 | 3 | 3,841 | 3,566 |
| `4a4d5813d59b` | 4,514 | 24,949 | 42 | 0 | 3 | 3,937 | 3,501 |
| **total** | **18,623** | **101,197** | **151** | **0** | | | |

18,623 dispatches for 17,757 repos means 866 re-leases (the identity-retry path, 6.5). ~5.4 responses per dispatch (101,197 ÷ 18,623, including the 8 preflight responses). **Zero secondary-limit hits in 5 h 40 m** — the reserve-and-pace design held; 151 transient 5xx were absorbed by the per-slot step-down. All four ended at `active_limit = 3`, `global_cooldown_seconds = 0.0`. The pool snapshot is also persisted live: `pool_stats_reporter` writes `result_summary = {"token_pool": stats}` at most every `pool_stats_interval = 5.0 s` (guarded `WHERE status='running'`), so the detail page can show per-account utilisation during the run.

## 7.4 The orchestration loop (`detect/orchestrator.py:1054 run_detection`)

1. If a limiter exists, bind a `Deadline(request_deadline_seconds)` to it — every limiter wait and retry sleep is then bounded by the run deadline (86,400 s for #166).
2. `ledger = PointsLedger()` — per-phase GraphQL point totals from response bodies.
3. **Candidates** (`_candidates`): `run_items` of the source run LEFT JOIN `repos`, with every field `COALESCE(run_item, repo)` (frozen snapshot wins; the live mirror fills gaps), plus `repos.default_branch`. Two decisions are encoded here:
   - `WHERE repos.visibility IS NULL OR visibility = 'public'` — "The corpus is public. A search run with an account's own token can match that account's private repos; keep them out of detection." Rows without a stored repo record are kept and rely on the cross-identity 404 retry.
   - `ORDER BY stargazers DESC NULLS LAST, repo_id` — scan order is popularity-first, so a run stopped early (or the `limit` top-N) covers the most-visible repos first, and the order is deterministic.
4. A `ThreadPoolExecutor(max_workers = cfg.concurrency)`. Run #166: `min(detect_concurrency=64, worker_limit=4×3=12) = 12` workers. The submit loop keeps exactly `max_workers` futures in flight (a bounded window, not "submit 17,757 futures"), each submitted through `contextvars.copy_context().run(...)` so cancellation and progress contextvars reach the worker.
5. `wait(in_flight, timeout=0.25, return_when=FIRST_COMPLETED)`; between completions it polls `cancellation.check()` every 0.25 s so **Stop takes effect within a quarter second even while every worker is blocked in a slow request**.
6. Per completed future: `scan.document = _repo_document(scan)`; a `RunCancelled` or `TokenPoolExhausted` propagates (the run cannot continue); any other exception becomes `_failed_scan(candidate, exc)` — an `unavailable: true` document with the exception as its only note — and is appended to `failures` (run warnings).
7. **Per-repo persistence in one transaction** (`deps.engine.begin()`): insert every hit as a `detection_evidence` row (`run_id, repo_id, pack_version, **hit.storage_fields()`), insert `(agent, channel)` facets into `detection_repo_filters` with `ON CONFLICT DO NOTHING`, and **upsert the repo's `run_items` row** (`ON CONFLICT (run_id, repo_id) DO UPDATE`) with the frozen corpus fields and `detection = scan.document`. Writing run_items as it goes is what lets the detail page show completed repos mid-run; the executor's final `_snapshot_items` then deletes and re-inserts the whole set from the payload ([01 §1.3](01-runtime-substrate.md)).
8. Then the scan is **stripped**: `hits.clear()`, `results.clear()`, `pr_result = None`, `history_stats = {}`. Comment: retaining "every hit and 100-entry history/PR map does not scale to a 60k-repository corpus". Only the compact `_SummaryContribution` and the per-repo document stay in memory.
9. `progress.report("detecting", done, total)` and a throttled pool-stats report.
10. `finally`: final pool report; unbind the deadline; `audit_buffer.flush()` (the barrier that drains every pending audit batch and re-raises the first write failure).
11. `partial = bool(failures) or had_partial_channels`, where `had_partial_channels` is true if **any** channel of **any** repo ended `partial` **or `unavailable`**.
12. The payload: items (per-repo documents), `result_summary = _fold_summary(...)` + `token_pool` stats, `field_stats = {"points": ledger, "token_pool": ...}`, `warnings = failures`, `detections_source = lambda: stream_detections(engine, run_id)` (so the bundle's `detections.csv` streams from the DB).

**Why run #166 is `partial`, precisely.** Not only the one oversized `AGENTS.md` the summary's `partial_channels` shows (`_fold_summary` keeps only the *first* note per channel via `setdefault`). The per-repo documents say:

| Condition | Repos | Source of the status |
|---|---|---|
| All eight channels `unavailable`, every note `"<channel>: repo not found"` | 179 | Repo deleted, privatised or renamed-away since the 2026-10-16 import; 404 on every identity |
| Only `file` `unavailable` ("file: repo not found"), history/PR/issue `ok` | 20 | The tree fetch used the *stored* `repos.default_branch` as the ref; for these repos that branch no longer exists (stored values include `0.31`, `v1`, `pure`), so `GET /git/trees/{ref}` 404s and `detect_files` maps every 404 to "repo not found" (`channels.py:430-436`) — a mislabel, the repo is alive |
| Synthetic failed scan, no channel statuses, note `KeyError: 'path'` | 20 | A crash, not a GitHub answer (`microsoft/mxc`, `shanselman/winget-tui`, `bootc-dev/bcvk`, `vfarcic/dot-agent-deck`, …). Root cause traced: for a v2 pack, `match_files` → `structured.evaluate_file_rules` emits evidence `{"source": "tree", "paths": [...]}` — **plural, no `path` key** — whenever a rule matches through more than one path (`relationship` rules such as `same_stem`/`same_tree`, or multi-clause `allOf`; `structured.py:494-497`). `detect_files` then built its content-probe list with `hit.evidence["path"]` for every hit whose `source == "tree"` (`channels.py:306-312`, which since PR #6 reads `evidence.get("path")`), raising `KeyError`. The exception is not one of the collector's caught types, so it escapes `_scan_repo` and the orchestrator records a `_failed_scan` with every channel lost for that repo |
| `file` `partial`: "content AGENTS.md: content exceeds 131072-byte cap" (26), a nested `AGENTS.md` (1), two caps in one repo (1) | 28 | Schema-v2 content byte cap ([06](06-trace-packs.md)) |

So `repos_unavailable = 219 = 179 + 20 + 20`, and 17,510 repos (98.6%) scanned with every channel `ok`. Two of those rows are genuine defects documented here for the first time: the default-branch-ref 404 mislabel and the `KeyError: 'path'` crash (catalogued in [15 — Known defects](15-known-defects.md) as D-2 and D-1, both fixed in PR #6). The 20 crashed repos were rescanned on 2026-12-05 as run #175 with run #166's settings and one token: no crash, one repo gone, 19 with signal.

## 7.5 One repo, one identity, then maybe another (`_scan_repo_from_pool`)

```
excluded = {}
while len(excluded) < 4:
    lease = pool.lease(exclude=excluded)       # TokenPoolRetryExhausted → stop
    with lease as deps:
        scan = _scan_repo(deps, ..., observer=pool.observe)
        if no channel failed with RETRYABLE or NOT_FOUND: return scan
        excluded.add(deps.token_fp)
        pool.raise_if_exhausted()
return last scan
```

The decision behind `_IDENTITY_RETRY_KINDS = {RETRYABLE, NOT_FOUND}`: "A not-found answer is identity-scoped: a repository one pooled account cannot see may be readable by another, so availability must not depend on the lease." GitHub answers 404 for both "missing" and "you can't see it". A repo is declared unavailable only after *every* identity has failed on it. That is why the 179 dead repos cost up to four full channel sweeps each and why #166 has 866 more dispatches than repos.

`_scan_repo` itself is strictly sequential within a repo, in cost order:

1. **GitLab short-circuit**: if `run_items.virtuals.forge` normalises to `gitlab`, call `collect_gitlab_repository(forge_project_id or full_name, pack, agents)` (`detect/gitlab.py`), map its `pr_metadata`/`branch`/`issue` results onto the requested channels, and mark every other channel `skipped` ("not available from the bounded GitLab collector"). (Not exercised by the GitHub-only Rust corpus.)
2. `file` → `detect_files(..., fast = scan_mode == "fast")`.
3. `hidden_ref` → `detect_hidden_refs` (only if selected; run #166 did not select it, pack `2026-11-15` supports it opt-in).
4. Any of `author/commit_trailer/bot` → **one** `detect_history` call (window = `windows.commits`), whose three results are split back out.
5. Any of `branch/label/pr_metadata` → **one** `detect_prs` call (window = `windows.prs`).
6. `issue` → `detect_issues` with `extra_entries = pr_result.stats["commenter_entries"]` — PR commenters and reviewers are fed into the issue-participant matcher so a coding agent that only ever comments on PRs is still seen as a participant.
7. Hits from all results are collected, keeping only hits whose channel was selected **or** is `content` (content evidence is emitted by the file collector but is its own channel), then `dedupe_hits`.

Every request carries an audit hook (`_audit_hook`) with phase `detect:file`, `detect:hidden-refs`, `detect:history`, `detect:prs` or `detect:issues`: it builds an `AuditRecord` (`run_id`, phase, token fingerprint, latency, rate-limit headers), adds the body's `rateLimit.cost` to the points ledger, forwards to the pool observer, and enqueues the record on the shared `AuditBuffer` (100-record batches, bounded queue of 4 batches, daemon writer thread — a network worker never blocks on an INSERT unless the writer is four batches behind).

## 7.6 The channels, request by request (`detect/channels.py`)

Every collector returns `ChannelResult(hits, status ∈ {ok, partial, unavailable, skipped}, note, stats, failure_kind ∈ {permanent, retryable, not_found})`. Transport exceptions (`PartialResultsError`, `ThrottledError`, `httpx.HTTPError`) never escape a collector: they become `partial` + `RETRYABLE`. HTTP statuses map via `_http_failure_kind`: `{401, 403, 408, 409, 425, 429} ∪ 5xx` → retryable; anything else permanent.

### `file` — `detect_files`

| Step | Request | Rule |
|---|---|---|
| 1. Tree | `GET /repos/{o}/{r}/git/trees/{ref}?recursive=1` (`enrich/trees_first.fetch_tree`). If `ref` is `None` (2,596 of run #87's rows have no stored `default_branch`) a `GET /repos/{o}/{r}` first discovers it. | Only `type == "blob"` entries with string paths. If `truncated`, a second non-recursive `GET /git/trees/{ref}` unions the root listing ("top-level files live there"). The ref is put into the path unencoded; literal `/` in branch names works (dev-log API facts). |
| 2. Match paths | none | `match_files(pack, presence, agents)` ([06](06-trace-packs.md)). |
| 3. Truncated? | up to `_TRUNCATED_PROBE_LIMIT = 20` `GET /contents/{path}` for the pack's literal paths not already present and not excluded | status → `partial`, note "tree truncated; literal-path probes used"; probed hits re-sourced as `contents`. |
| 4. `.gitignore` | `GET /contents/.gitignore` with `Accept: application/vnd.github.raw+json` | `detect/gitignore.py:gitignore_evidence` (since PR #6, D-18) matches the file twice. First, every non-comment line is read as a path, as before; those matches keep counting, so parsing alone never moves the headline. Second, the lines are parsed as gitignore patterns: a leading `/` or `**/` stripped, `x` and `x/` both tried, `x/*` as the folder, `a/**/b` as `a/b`, `dir/*.lock` as its folder, `!x` as the path it names. A match only the parsed form finds gets `normalized_only` and no current presence: stored, held out of the headline until labelled. Each hit carries its raw `line` and a `gitignore_class` (`folder`, `instruction_file`, `tool_artifact`, `negation`, `pattern`), one hit per (rule, line). An ignored `.claude/` is evidence the tool is used locally even though nothing is committed. A fetch error makes the channel `partial`. |
| 5. Content candidates | per path, `GET /contents/{path}` raw, with `Range: bytes=0-{limit-1}` when the pack has a byte cap | v1 packs: up to `_CONTENT_PROBE_LIMIT = 5` hit paths + 5 generic paths (`AGENTS.md`-style files in `generic_weights`). v2 packs: `content_candidates(pack, paths, targeted_only=fast)` — path-prefiltered, capped by `pack.content_candidate_limit` (cap reached → `partial`). A `206 Partial Content` reply means the file is larger than `pack.content_byte_limit` (131,072 for `2026-11-15`) → `partial` + diagnostic `parse_failure`; the bytes are never parsed. A `200` whose text is over the cap is rejected the same way after download — in run #166 that second check caught all 28 cases, because GitHub ignored the `Range` header ([15](15-known-defects.md) D-13). |
| 6. Predicates | none | v2: `evaluate_file_rules(pack, paths, fetched_texts)` ([06](06-trace-packs.md), `structured.py`) replaces all rule-bearing tree/contents hits with structured matches (`hit_from_rule(rule, "file", evidence, forge="github", role=rule.semantics.role or "repository_file")`). v1: `classify_agents_md(text, known_agents)` on generic files → `content` hits with `cue`, `snippet` (e-mail-redacted, D-21), `confidence`, `classifier`. |
| Errors | | `RequestFailed(404)` anywhere in the tree step → `unavailable` "repo not found" `NOT_FOUND`; other `RequestFailed` → `partial` "tree: …". |

`fast` mode's whole effect is `targeted_only=True` in step 5: broad-pattern content rules (every `.github/workflows/*.yml`, every compose file) are not read. The estimate module records why it matters: measured on run #165 (same pack, full mode) the file channel cost **8.5 REST calls per repo** versus **3.4** on schema-v1 run #155 — the extra ~5.5 are broad reads (`_BROAD_CONTENT_REST_CALLS = 5.5`). Fast mode brings the v2 pack back to 3.0.

### `author`, `commit_trailer`, `bot` — `detect_history` (one GraphQL query)

```graphql
repository(owner, name) {
  defaultBranchRef { name }
  object(expression: "HEAD") { ... on Commit {
    history(first: $limit) { totalCount nodes {
      oid committedDate message
      author    { name email user { login } }
      committer { name email user { login } } } } } }
}
rateLimit { cost limit used remaining resetAt }
```

- Walks `HEAD` (the default branch) — `first: 100` for #166.
- `totalCount` → `total_commits` (lifetime commits on the default branch; used for history coverage).
- Each node yields an author entry and a committer entry `{login, name, email, commit, role, observed_at}`. **Both** go to the bot matcher. **Noise commits** (`is_noise_commit(message)`, [06 §6.3](06-trace-packs.md): first line starting `Merge ` or `Revert `, `chore(…): bump|release|version`, a bare version number, or `[skip ci]`) are excluded from identity and message matching and from the commit-ratio denominator.
- `match_author_identities` → `author` hits; `match_commit_messages` (message/trailer text, e.g. `Co-Authored-By: Claude`) → `commit_trailer` hits; `match_bots` → `bot` hits ("generic bot evidence only").
- Ratio sets: `commit_oids = non-noise oids − bot oids`; `author_oids`/`trailer_oids` count only hits whose `metric_eligibility.current_commit_ratio` is true (v2) — a historical or review-only rule must not inflate today's AI-commit ratio; `human_oids = commit_oids − ai_oids`.
- Stats carried to the document: `commits` (eligible), `window_commits` (nodes seen), `total_commits`, the oid sets, `committed_at` per oid, `authored_oids`, `historical_oids`.
- `_graphql` wrapper: up to `_GRAPHQL_BODY_ATTEMPTS = 3` body-level attempts (on top of `request_with_retry`'s 3 HTTP attempts) with `0.5 × 2^attempt` s sleeps, retried only for errors whose text contains `rate limit`, `timeout`, `timed out`, `internal`, `service unavailable`, `something went wrong`, `execution error`. A `NOT_FOUND` error type or "could not resolve to a repository" with `data.repository == null` → `unavailable` + `NOT_FOUND`.

### `branch`, `label`, `pr_metadata` — `detect_prs` (one GraphQL query, paged fallback)

```graphql
pullRequests(first: $limit, after: $after, orderBy: {field: CREATED_AT, direction: DESC}) {
  pageInfo { hasNextPage endCursor }
  nodes { number createdAt headRefName bodyText author { login }
    labels(first: 20) { nodes { name } }
    comments(first: 50) { nodes { author { login } bodyText @include(if: $commentBodies) } }
    reviews(first: 50) @include(if: $reviews) { nodes { author { login } state bodyText @include(if: $commentBodies) } }
    commits(first: 100) { nodes { commit { oid author { user { login } } } } } } }
```

- `commentBodies = pack.requires_comment_bodies` and `reviews = pack.schema_version >= 2` — "Reviews feed only schema-v2 reviewer rules; v1 packs keep their original query cost and evidence." GraphQL `@include` directives mean the *same* query text serves every pack and the cost changes only when the pack needs the data.
- **Fallback for heavy repos** (`_fetch_pr_payload`): if the single 100-PR request fails (a `504` gateway timeout on a big PR window was the dominant failure of the first full API attempt — `design/detection-options.md` records 35 of them in detection #3), retry with page sizes `_PR_FALLBACK_PAGE_SIZES = (50, 25, 10)`, following `endCursor`, de-duplicating by PR number, and failing the page walk on a repeated or missing cursor. `unavailable` is returned immediately (no point paging a missing repo).
- Both PR queries also fetch `isCrossRepository` and `authorAssociation`; branch, label and body hits carry them as `pr_cross_repository` / `pr_author_association`, so an outside fork's PR can be told apart from the repo's own work ([15](15-known-defects.md) D-19).
- `match_pr_metadata` (head-branch → `branch`, labels → `label`, body text → `pr_metadata`) + `match_pr_authors` (agent logins as PR author → `pr_metadata`); then filtered to selected channels.
- **PR → commit propagation** (`attribution.propagate_pr_commits`): when a PR carries agent evidence, every commit in that PR's `commits(first: 100)` list **whose author login equals the PR's author** inherits the evidence as a `pr_metadata` hit with `{pr, commit, propagated: true}`. For v2 rules only hits whose eligibility includes `authorship` or `generated_code` propagate (a reviewer bot's comment does not make the PR author's commits AI-written). This is "the Codex mechanism" (Codex-created PRs name the agent in the PR, not necessarily in each commit). Squash-merge imprecision is documented. `ratio_propagated_oids` (only `current_commit_ratio`-eligible propagations) are moved from the human to the AI side of the ratio — but only for oids already in the commit window (`propagated & human`).
- Stats: `created_at` per PR number (dates PR evidence for `first_signal_at`), `commenter_entries` (PR commenters as role `pr_commenter`, reviewers as `pr_reviewer`, with body if requested), handed to the issue channel.

### `issue` — `detect_issues`

`issues(first: $limit, orderBy: CREATED_AT DESC) { number createdAt author{login} assignees(first:10){…} comments(first:50){ author{login} bodyText @include(if:$commentBodies) } }`. Participants with roles `author`, `assignee`, `commenter` (plus the PR `pr_commenter`/`pr_reviewer` entries) go to `match_issue_participants`, which maps each role to a v2 rule channel (`issue_author`, `issue_assignee`, `issue_commenter`, `pr_commenter`, `pr_reviewer`, plus `service_account` rules), requires a full-match on the login and, if the rule has one, a `body_regex` search on the comment body. Hits from `pr_*` roles are emitted on the `pr_metadata` channel, not `issue` — the "sibling channel" the orchestrator's comment refers to. Note text: "window: most recent 100 issues; PR comments included".

### `hidden_ref` — `detect_hidden_refs` (opt-in, v2 packs)

For each namespace the pack declares (`pack.hidden_ref_namespaces()`), `GET /repos/{o}/{r}/git/matching-refs/{prefix}`; up to `content_candidate_limit` refs; for rules with an `identity` constraint, `GET /git/commits/{sha}` to read author/committer name/email/date. Evidence `reachability: "github_matching_ref"`. Estimated at 6 REST calls per repo (five namespaces + tip identity).

## 7.7 From hits to a per-repo document (`_repo_document`)

```json
{ "agents": [...], "generic_markers": [...], "content_attribution": [...],
  "channels": {"file":"ok", ...}, "unavailable": false,
  "first_signal_at": "...", "oldest_scanned_commit_at": "...",
  "total_commits": N, "history_window_commits": N, "history_eligible_commits": N,
  "history_coverage": 0.0–1.0, "history_complete": bool,
  "commit_ratio": 0.0–1.0, "adoption_level": "none|experimental|limited|consistent|pervasive",
  "notes": [...],
  "lifecycle": [...per family...], "ever_observed": [...], "currently_configured": [...],
  "current_activity": [...], "historical_activity": [...], "authored_commits": N,
  "review_participation": [...], "orchestration_only": [...], "legacy_markers": [...],
  "recovery_checkpoint": [...], "ambiguous_lineage": [...], "rejected_noise": [...] }
```

- **Agents (`_agent_projection`)**: named hits = positive, non-bot, non-`Generic`. If any *direct* (non-`content`) hit exists, agents = those; content hits are ignored. Only when there is no direct evidence do `content` hits become the agents, with `content_attribution` details. Docstring: "This prevents a shared `AGENTS.md` from adding agents on top of stronger evidence." `Generic` evidence (`AGENTS.md`, `AI Assistant`, `ai-generated`) is kept visible as `generic_markers` but **never scored** — "describe a convention, an identity alias, or a PR label, not a product."
- **Lifecycle (`_lifecycle_projection`)**, for v2 hits (`rule_id` set): grouped by `family_id`; negative hits go to `rejected_noise`. Per family: `ever_observed` (presence-eligible or historical), `current_presence` (current *and* presence-eligible), `currently_configured` (semantics `configuration` and current), `current_activity` (current, activity-eligible, semantics not configuration/orchestration), `historical_activity`, `review_participation`, `orchestration_only` (orchestration without authorship), `legacy_marker_present` (the exact note "Legacy marker present; current use unknown"), `recovery_checkpoint`, `ambiguous_lineage`, and distinct `authored_commits`. **When a lifecycle projection exists, `agents` is replaced by `current_families`.** Since PR #6 (merged as `afd01f3`; decision ledger 14.9) that is the **coding-agent headline**: families with current presence through evidence *other than review participation*, whose family id is in a coding-agent category (`Pack.headline_family_ids()`: `active`, `legacy-only`). A third list, `use_evidence_families`, holds the headline families that also have current evidence of *use*: semantics `activity`, `authorship` or `generated_code`, so commits, PRs and branches, not configuration, orchestration or review (decision ledger 14.9); each family card carries the matching `use_presence` flag. Two more lists keep the rest visible: `review_only_families` (current presence only through AI review) and `other_current_families` (adjacent, watch and other non-agent categories). `currently_configured` is judged per hit, so a legacy file no longer rides on another hit's currency (D-4). The document also records `snapshot` (`tree_sha`, `tree_ref`, `head_oid`: what the scan read, D-20) and `signal_commits_before_repo_created` (imported history, D-19). Run #166 predates this and still stores the broad list.
- **Ratio** (`_ratio_sets`): `ratio = |ai| / (|ai| + |human|)` over the 100-commit window, computed only if at least one of `author`/`commit_trailer` was selected and every selected one of them is `ok`; PR-propagated commits already in the window move from human to AI. `adoption_level(ratio)` ([06](06-trace-packs.md): thresholds) → none/limited/consistent/pervasive.
- **History coverage**: when history is ok and both counts are known: `total == 0 and window == 0` → coverage 1.0, complete; `window <= total` → `window/total`, complete iff equal; `window > total` → note "inspected window exceeds frozen total; coverage unknown". `total_commits` prefers the live GraphQL `totalCount`, else the frozen `run_items.commit_count`, and the chosen value is written back into the run item.
- **`first_signal_at`**: the earliest commit date (`committed_at[oid]`) or PR `createdAt` among positive non-bot hits.

Run #166's per-repo adoption levels: none 10,072 · pervasive 4,431 · limited 1,684 · consistent 1,570 · **experimental 0**. The zero is structural, not empirical: `adoption_level` (`attribution.py:404`) calls a ratio `experimental` only below 0.01, but with a 100-commit window the smallest non-zero ratio is 1/100 = 0.01, which is `limited`. `experimental` is reachable only when the eligible-commit denominator exceeds 100, i.e. with `windows.commits` > 100 (API) or a deeper clone (git). (Before commit `7e4ce6f`, 2026-10-19, a ratio of exactly 0 was also called `experimental` — run #99's 6,540 "experimental" repos all have ratio 0.0.)

## 7.8 The run summary (`_scan_contribution` → `_fold_summary`)

Two subtleties make `result_summary` numbers differ from raw evidence counts, and both are deliberate:

1. **`agents` and `channels` count *hits*, not repos, and only scored hits**: a hit counts if its channel is not `bot`, its agent is not `Generic`, its agent is in the repo's projected `agents`, and (v2) its rule is `current_presence`-eligible. So run #166's summary has `"Claude Code": 447,360` (evidence hits across repos, not 447k repos), no `bot` key at all, and `file: 21,859` against 28,945 `file` evidence rows (the difference: `Generic` rows, rows whose agent is not in the repo's projected `agents`, rows from rules that are not current-presence-eligible, and content fallbacks that were not used).
2. **`repos_with_signal`** counts repos whose projected `agents` minus `Generic` is non-empty. For runs made with PR #6's code (on `main` since `afd01f3`) that is coding-agent adoption; the summary adds `repos_review_only` and `repos_any_ai` (= both), and reports the headline as two bounds (decision ledger 14.9): `repos_with_signal` is the upper bound (a coding agent configured now or used), `repos_with_use_evidence` the lower bound (headline repos with a non-empty `use_evidence_families`), and `repos_without_use_evidence` the headline repos whose document says they have none. The lower-bound keys appear only when some document carries `use_evidence_families`, so summaries of older runs don't show a false 0. Signal repos folded from documents without the field (a git-mode run resumed across the change) are counted in `repos_use_evidence_unknown`, never as "without". `repos_other_only` counts repos whose only current families are adjacent, watch or other non-agent ones. "Current" is a property of the rule, not of the evidence: a rule counts unless its lifecycle is `legacy` or `retired`. The lower bound therefore means "evidence of use in the scanned window", which is the latest 100 commits, 100 PRs and 100 issues (`windows`). Only 19.1% of Rust repos fit entirely inside it, so older use is missed. Evidence types that are neither use nor configuration (`orchestration`, `recovery_checkpoint`, `historical_lineage`, `ambiguous_lineage`) count toward the upper bound only; on run #166 no headline repo rests on them alone. Review hits are left out of the `agents`/`channels` hit counts. Run #166 (broad definition): **12,974 / 17,757 (73.1%)**. Replaying run #166's stored evidence through the new projection gives **12,730** under its own pack (`2026-11-15`, whose builder bug files adjacent families under `aider`, so D-16's filter can't see them) and **12,704 (71.5%)** with the `2026-12-01` filing (what a rebuild under that pack would give); the code then counts 246 review-only repos (244 plus 2 whose only other evidence is adjacent) and 26 adjacent-only ones. Split by evidence type (stored hits of run #166, `2026-12-01` filing): **10,033 (56.5%)** have evidence of use, 1,598 (9.0%) only a committed configuration file, and 1,073 (6.0%) only a `.gitignore` line, so the two bounds for Rust are **56.5% to 71.5%**. Counting run #175's rescan of the 20 crashed repos with run #166 gives 12,723 (71.7%) and 10,050 (56.6%). Of the use group, 910 repos rest on a branch name alone (782 of them `codex.branch`, 130 the substring `claude` branch rule) and 750 on PR-author evidence alone (731 of them the Claude Code PR footer, `claude-code.generated-pr-body`), all still unlabelled. Contrast `detection_repo_filters`: 38,628 facets = distinct `(repo, agent, channel)` among positive, non-Generic, current-presence-eligible hits.

Run #166's summary, verbatim where it matters:

```
repos_scanned 17,757 · repos_with_signal 12,974 · repos_unavailable 219
commit_ratio 0.1826 → adoption_level "consistent" · first_signal_at 2024-11-19T04:14:05Z
channels (scored hits): commit_trailer 304,749 · pr_metadata 249,985 · branch 54,160
                        author 31,771 · file 21,859 · label 3,236 · issue 1,362
lifecycle: authored_commits 263,727 · ever_observed 29,871 · current_activity 15,477
           currently_configured 14,123 · review_participation 3,191 · historical_activity 243
           legacy_markers 223 · orchestration_only 10 · ambiguous_lineage 3 · recovery_checkpoint 0
top agents (scored hits): Claude Code 447,360 · CodeRabbit 80,391 · Codex 76,172
           Copilot 20,576 · Cursor 13,891 · Google Antigravity/Gemini Code Assist 7,620
           Jules 6,359 · Devin 4,410 · Sourcery 3,820 · Amp 1,985 · OpenCode 1,042 …
           (60 agent keys in total)
partial_channels: {"file": "content AGENTS.md: content exceeds 131072-byte cap"}
scan_mode "fast" (key present only for fast runs, "so summaries from before fast mode stay valid")
```

Raw `detection_evidence` per channel for comparison (rows / distinct repos): commit_trailer 305,164 / 7,513 · pr_metadata 249,985 / 7,116 · bot 81,244 / 4,322 · branch 54,277 / 4,457 · author 31,922 / 1,114 · file 28,945 / 11,225 · label 3,316 / 276 · issue 1,362 / 115 — 756,215 rows in total.

## 7.9 The estimate the options page showed (`detect/estimate.py`)

```
rest_calls     = Σ_selected REST channels: candidates × calls   (file 3.0 | 8.5 v2-full; hidden_ref 6.0)
graphql_points = Σ_groups selected: candidates × {history 1, PR 3, issue 2}
hourly/token   = 5,000 − (400 if tokens == 4 else 0)
quota_hours    = max(rest_calls, graphql_points) / (hourly × tokens)
latency_hours  = candidates × seconds_per_repo / concurrency / 3600     (if seconds_per_repo given)
hours          = max(quota, latency); bound = "quota" | "latency"
```

`MEASURED_SECONDS_PER_REPO = 15.0` comes from run #155 (7,245 repos in 151 min at 12 workers). For run #166's exact configuration the pinned test (`tests/unit/test_detect_estimate.py::test_latency_floor_applies_when_quota_is_not_the_bottleneck`) gives: `graphql_points = 106,542`, `rest_calls = 53,271`, `quota_hours = 5.79`, `latency_hours = 6.17`, **estimate 6.17 h, bound "latency"**. Actual: **5 h 40 m 07 s (5.67 h)**, 8% under the estimate. The audit log doesn't support the "latency" label ([13 §13.5](13-run-166-walkthrough.md), re-measured 2026-12-06): GitHub requests filled only about half of the 12 slots (1.4–1.9 of 3 in flight per identity), throughput tracked the pacer's budget rate in a large share of 10-minute windows, core sat at the reserve in the first window, and the run beat the quota figure only because GitHub kept two GraphQL counters per token, each staying well under 5,000 while the token spent ≈ 7 points per repo. So "latency" here is a label for an empirical rate (pool, pack and client together), not a floor that lower network latency would lower. If GitHub serves one counter, this corpus is quota-bound at ≈ 6.8 h. The same corpus in v2 *full* mode estimates 8.2 h quota-bound; that 2+ hour difference is why fast mode exists.

## 7.10 The run history that produced these decisions

Every API attempt on corpus #87 left a record:

| Run | Date | Pack | Mode | Outcome | What it taught |
|---|---|---|---|---|---|
| detection #3 (over search #41, the earlier import of the same 17,757 repos) | mid-Oct | v1 | single token | stopped deliberately at 1,359/17,757 (41,189 evidence rows, 882 repos) | Burned the hourly GraphQL budget in 19 min, then sat 36 min at zero; abuse-detection 403s ("retry after 60–300 s") from minute one; 35 gateway 504s on the largest PR queries; PR phase 832 calls averaging 5.1 s. Its 41,189 rows became the ground truth that validated git detection ([08](08-git-hybrid-detection.md)), and the 504s motivated the paged PR fallback (`design/detection-options.md`) |
| #155 | 2026-11-13 | `2026-10-19` (v1) | pool4 | cancelled after 151 min, 7,245 repos | The 15 s/repo/worker rate constant (empirical, not a latency floor; [13 §13.5](13-run-166-walkthrough.md)); 3.4 file REST calls/repo |
| #163 | 2026-11-15 03:59–09:35 | `2026-11-15` (v2) | pool4, full | cancelled | First v2 API attempt on this corpus (#161 before it, and #170 and #172 after #166, were 10–16-repo test runs) |
| #164 | 09:36–12:37 | `2026-11-15` | pool4, full | failed: orphaned (server restart) | |
| #165 | 12:39–15:35 | `2026-11-15` | pool4, full | failed: orphaned (server restart) | Measured 8.5 file REST calls/repo for v2 full → `_BROAD_CONTENT_REST_CALLS = 5.5` and fast mode |
| **#166** | **15:38–21:18** | **`2026-11-15`** | **pool4, fast** | **partial (219 unavailable, 28 capped files)** | **The reference API run.** Also overturns a 2026-10-15 conclusion: `design/detection-options.md` argued labels and comments "together produced one evidence row" under the v1 pack, so a hybrid was unnecessary; under the v2 pack's participant rules #166 stored 3,316 `label` and 1,362 `issue` rows (276 and 115 repos) |
