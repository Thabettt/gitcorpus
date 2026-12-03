# 15 — Known defects, sharp edges and open questions

[← index](README.md) · [← 14 Decision ledger](14-decision-ledger.md) · [16 Constants index →](16-constants-index.md)

Everything here was found while tracing the code, run #166's stored data and the CI history for this bundle, or is recorded as open in the project's own findings notes. Each entry names the location, the evidence, the effect, and a fix direction. Entries marked **new** were not documented anywhere in the repository before this bundle.

Severity: **A** = wrong data in a stored result · **B** = misleading label or count · **C** = latent / edge case · **D** = design limit, by choice.

---

## Detection

### D-1 · `KeyError: 'path'` kills a whole repo's scan (A, new)

- **Where**: `detect/channels.py:281-283` (`hit_paths = sorted({hit.evidence["path"] for hit in hits if hit.evidence.get("source") == "tree"})`), fed by `detect/structured.py:494-497`.
- **Mechanism**: for a schema-v2 pack, `match_files` → `evaluate_file_rules` emits `{"source": "tree", "paths": [...]}` (plural) when a rule matches through more than one path — `relationship` rules (`same_stem`, `same_tree`) and multi-clause `allOf`. The subscript raises `KeyError`, which none of `detect_files`'s `except` clauses catch (`RequestFailed`, `PartialResultsError`, `ThrottledError`, `httpx.HTTPError`), so it escapes `_scan_repo`; `run_detection` turns it into `_failed_scan` — **every channel of that repo is lost**, not just `file`.
- **Evidence**: run #166, 20 repos with `detection.notes == ["KeyError: 'path'"]` and `channels == {}` (e.g. `microsoft/mxc` ★1,395, `shanselman/winget-tui`, `bootc-dev/bcvk`, `vfarcic/dot-agent-deck`, `zircote/rlm-rs`, `antithesishq/snouty`). They are counted in `repos_unavailable` (219).
- **Also exposed: git and hybrid runs.** `detect/local_channels.py:119` and `:164` build `probe_order` / `probe_paths` with the same `hit.evidence["path"]` subscript over `source == "tree"` hits, so a v2-pack git scan of the same repos would crash the same way (git runs #99/#101 used v1 packs, which never emit `paths`).
- **Fix**: use `hit.evidence.get("path")` and skip `None` (the `hit_paths` list is only used for v1 content probing anyway), or normalise multi-path evidence to also carry its first path. Add a unit test with a `same_stem` rule. Rescan or rebuild the 20 repos.

### D-2 · Stale stored default branch is reported as "repo not found" (B, new)

- **Where**: `detect/orchestrator.py:168` passes `candidate["default_branch"]` (from the mutable `repos` mirror) as `ref`; `enrich/trees_first.fetch_tree` requests `GET /git/trees/{ref}?recursive=1`; `detect_files` maps *any* `RequestFailed(404)` to `status="unavailable", note="repo not found", failure_kind=NOT_FOUND` (`channels.py:399-405`).
- **Evidence**: run #166, 20 repos whose only note is `file: repo not found` while `author`, `pr_metadata`, `issue` … are `ok` and `total_commits` is in the hundreds/thousands (e.g. `CellScript-Labs/CellScript` stored branch `0.31`, `apollohg/react-native-rich-text-editor` `v1`, `gold-silver-copper/grift` `pure`). The history channel walks `object(expression: "HEAD")` and never sees the problem; only the tree fetch uses the stored name. Because `NOT_FOUND` is identity-retryable, each of these repos was retried on all four pool identities before giving up.
- **Effect**: file evidence missing for 20 live repos; they inflate `repos_unavailable` and are labelled as gone.
- **Fix**: fetch the tree at `HEAD` (or read `defaultBranchRef.name` from the history query, which already requests it) instead of the stored name; on a tree 404 with a non-null ref, retry once with `ref=None` (which discovers the live default branch via `GET /repos/{o}/{r}`).

### D-3 · Pack `2026-11-15` builder bugs (A — fixed in `2026-12-01`; run #166 rebuild pending)

Adjacent/watch families filed under `family_id = 'aider'` (429 repos, 381 misfiled), `.cursorrules` and OpenHands paths under two lifecycles, six compatibility twins, 13 retired-family rules written as `legacy`. Full account and the expected rebuilt numbers: [06 §6.10](06-trace-packs.md). The planned `scripts/rebuild_run.py` does not exist yet.

### D-4 · `currently_configured` depends on hit order (C, documented 2026-11-29)

- **Where**: `detect/orchestrator.py:569-572` — `currently_configured` checks the family card's *running* `current_presence`, not the hit's own flags, so a configuration hit processed before the first current-presence hit does not set it.
- **Evidence**: the 2026-11-29 trial found no affected repo before or after the `2026-12-01` corrections.
- **Fix**: evaluate `semantics == "configuration" and hit.is_current and hit.metric_eligibility.get("current_presence")` per hit ("a separate small commit, with a test, and it changes no numbers").

### D-5 · `partial_channels` shows one note per channel, not the reason a run is partial (B, new)

- **Where**: `_fold_summary` uses `partials.setdefault(key, note)` and only collects channels whose status is `partial` — never `unavailable` — while `run_detection` marks the run partial if *any* channel of any repo is `partial` **or `unavailable`**, or any repo crashed.
- **Evidence**: run #166's summary shows only `{"file": "content AGENTS.md: content exceeds 131072-byte cap"}`, but the run is partial because of 179 dead repos, 20 stale-ref repos, 20 crashed scans and 28 capped files. The 2026-11-29 note likewise describes #166 as "`partial` (1 incomplete shard)" — the `incomplete_shards = 1` column is a boolean, not a shard count (see D-6).
- **Fix**: store per-cause counts (`unavailable_repos`, `crashed_repos`, `partial_by_channel: {channel: count}`) alongside the first note.

### D-6 · `runs.incomplete_shards` means "partial" for detect runs (B)

`execute_run` writes `incomplete_shards = 1 if payload.incomplete else 0` for every run kind (`serve/executor.py:527`). For a find run it reads like a shard count and is not one either. Rename or document; consoles and docs that print "1 incomplete shard" for a detection are misreading a boolean.

### D-7 · `experimental` adoption level is unreachable at the default window (B, new)

`adoption_level` (`attribution.py:391`): `experimental` iff `0 < ratio < 0.01`. With `windows.commits = 100` (API) or `clone.depth = 100` (git), at most 100 eligible commits exist, so the smallest non-zero ratio is 0.01 → `limited`. Run #166: 0 repos `experimental`. History matters when reading older runs: until commit `7e4ce6f` (2026-10-19, "classify zero-AI repos as none") a ratio of exactly `0.0` was labelled `experimental`, which is why git run #99 shows 6,540 `experimental` repos — every one with `commit_ratio = 0.0` — while run #101 (same corpus, after the fix) shows 9,906 `none` and no `experimental`. Either document the level as "only with windows > 100" or define levels on counts for small windows.

### D-8 · Summary `agents` / `channels` are hit counts (B — documentation hazard)

`result_summary.agents["Claude Code"] = 447,360` is a count of scored *hits*, not repos ([07 §7.8](07-api-detection.md)). The 2026-11-29 note had to warn that "`Aider: 611` counts evidence rows, not repos". Rename to `agent_hits` / `channel_hits` in a future summary schema or add repo counts next to them.

### D-9 · Tree ref is interpolated into the URL path unencoded (C)

`trees_first.fetch_tree` builds `/git/trees/{ref}?recursive=1` with the raw branch name. `/` inside branch names works (live-verified), but a branch containing `#`, `?` or `%` would be truncated or misparsed by URL handling. `_raw_text` quotes `ref` in the query string; the tree path does not. Quote with `safe="/"`.

### D-10 · Result `detections.csv` in the bundle is a point-in-time file (D)

The bundle's `detections.csv` is written once at run end; exports never serve it for detect runs — they regenerate from the database (`docs/development-log.md`, 2026-10-18) because cached bundle files went stale-by-schema. The file is kept as part of the frozen bundle; treat the DB as authoritative.

### D-11 · API crashes are "unavailable" but never "failed" (B, new)

`detect/orchestrator.py:999` calls `_failed_scan(candidate, exc)` without a `failure_class`, so the 20 crashed repos of run #166 have `failure_class = null`. The analysis `failed` total (`detection->>'failure_class' IS NOT NULL`, `serve/analysis.py::_totals`) therefore reports **0** for a run in which 20 scans raised; the repo CSV's `failure_class` column is blank for them. Git runs classify every failure (`dead`/`transient`/`local`/`fatal`). Fix: pass `failure_class="fatal"` (as `git_orchestrator._settle_scan` already does for its own crash path).

### D-12 · The pool's cost profile under-prices v2 PR queries (C, new)

`detect/token_pool.cost_profile` and `detect/estimate._GRAPHQL_GROUPS` price the PR query at 3 points. Run #166's points ledger (`bundle.json → field_stats.points`) shows **72,424 points over 18,118 PR responses ≈ 4.0 each** — v2 packs add `reviews(first: 50)` to the query. Total GraphQL spend was 126,799 points against an estimated 106,542 (+19%). Harmless while runs are latency-bound (#166 never got within 1,500 points of the reserve after its first window), but the pacer and the quota estimate will be optimistic for corpora where quota binds. Fix: price the PR group by pack schema (3 for v1, 4 for v2) or read the measured `rateLimit.cost` back into the pacer.

### D-13 · `Range` does not cap content downloads (C, new)

`channels._raw_text` sends `Range: bytes=0-{limit-1}` and treats `206` as "over the cap". Run #166's audit log has **zero** `206` responses among 46,770 file-phase calls: the raw-contents endpoint returned whole files, and all 28 cap violations were caught by the post-download length check in `_probe_content`. The cap protects the parsers, not the network. Document it, or check `Content-Length` before reading the body.

### D-14 · The GitLab collector forwards its token across redirects (C, new)

`detect/gitlab.py:27-32` builds one `httpx.Client` with `follow_redirects=True` and puts `GITLAB_TOKEN` in a client-wide `PRIVATE-TOKEN` header. On a redirect to another origin, httpx strips only `Authorization` (`httpx/_client.py:_redirect_headers`), so `PRIVATE-TOKEN` goes to the redirect target too. `GITLAB_API_URL` may also be any URL, `http://` included. The GitHub client does the opposite: credentials only to `https://api.github.com`, and every redirect re-checked ([02 §2.2](02-github-transport.md)). The path runs only for run items whose `virtuals.forge` is `gitlab` ([07 §7.5](07-api-detection.md)), so no run in this bundle touched it. Fix: `follow_redirects=False` with a same-host check like `gh_client`'s, and refuse a non-HTTPS base URL when a token is set.

### D-15 · An `exists: false` content predicate can never match (C, new)

`detect/structured.py:_predicate_matches` first checks `bool(predicate["exists"]) != exists` and then returns `False` whenever the path is missing (`if not exists: return False`). So a predicate that asks for a key to be *absent* passes the first check and fails the second, every time. No frozen pack uses it today (all 54 `exists` predicates across `packs/` are `true`), so no stored result is affected. It would bite the first rule written as "configured without X". Fix: return `True` right after the `exists` check when `exists` is false and the predicate asks for nothing else. Add a test for that case.

## Runtime

### R-1 · One executor thread serialises everything (D)

Ruling R30. A 5 h 40 m detection blocks every other run and every `GET /vsearch/repos` cache miss (priority 0 only beats *queued* runs). By design for a single-operator tool; the README lists it under "Known operational constraints".

### R-2 · Restarting the server orphans the running job (D)

`recover_orphaned_runs` marks queued/running rows `failed: orphaned`. API detections do not checkpoint, so a restart throws away hours of work — runs #164 (3 h) and #165 (2 h 56 m) on corpus #87 were both lost this way on 2026-11-15 before #166 succeeded. Git/hybrid detections keep clean per-repo checkpoints and resume.

## Packs and precision (open research questions, not bugs)

- `.gitignore` lines count as configuration evidence: 79 of 155 `.cursorrules` matches and 18 of 20 sampled single-source `.cursor/` repos in #166 are `.gitignore` lines, often boilerplate lists — "the largest open precision issue" (2026-11-29 note).
- Weak single-source rules: `AGENT.md` → Amp (0/30 supportive), `memory-bank/`/`memory_bank/` → Cline (0/26).
- No per-rule precision for 223 of 516 positive rules; lifecycle of 321 rules never source-checked.
- Products within a family are not separable for most families (Claude Code 2.3% attributable).

## Exports

### X-1 · Comparison CSV columns that do not mean what their names say (B, new)

`serve/runs.py::_integrated_row_cells`: `agents_found` / `agent_count` are filled from `document.agents` — for schema-v2 runs that is "families with **current** presence", not every family ever observed (the local variable is even named `ever_observed`); `created_at` is a second copy of `first_signal_at`; `oldest_scanned_commit_at` is always written blank although the document carries it; `history_complete` prints `false` when the value is unknown (`None`); `is_active_last_90d` and every `*_days_ago` column are relative to the moment of export, so two exports of the same run differ. Adjacent and watch families are included in `agents_found` / `agent_count` (the "count narrowly" rule is not applied). Fix: rename or fill from the right fields, emit blank for unknown, and add an `exported_at` column.

### X-2 · Detection windows are not adjustable from the console (B, new)

`POST /detections/from/{run_id}` (`serve/detect.py:1173`) always submits `windows = {commits: 100, prs: 100, issues: 100}`. `parse_detect_spec` accepts 1–1,000 and the README and `docs/detection-tiers.md` describe the windows as adjustable per run, but no form field or JSON route sets them. Only `clone.depth` (1–5,000) is adjustable. Either add the controls or correct the docs.

### X-3 · Bundles never carry raw upstream JSON (B, new)

- **Where**: `serve/executor.py:45` declares `RunPayloadItem.raw: dict | None = None`, and `_bundle_item` (`executor.py:119-120`) writes `item.raw` when it is set, otherwise `_snapshot_item(item)`. None of the four constructors sets `raw`: `serve/runner.py:847` (find), `serve/app.py:291` (import), `detect/orchestrator.py:1097` (API) and `detect/git_orchestrator.py:1179` (git/hybrid).
- **Effect**: every bundle item is a run-item snapshot, the same columns as `run_items` (plus the `detection` document for detect runs). The README promises otherwise: Stage 9 says the run persists "the raw upstream JSON per repo", and the glossary, the comparison table and `PRODUCT.md` all speak of raw upstream responses or evidence. A study that cites the bundle as its "raw layer" has the normalised snapshot, not GitHub's response.
- **Fix**: either have the hydration path keep the GraphQL node per repo in `raw` (bundle size grows, chiefly for find runs), or correct the four doc passages to say "snapshot".

## Tests and CI

### T-1 · Tests depended on the developer's GitHub tokens (C, new; fixed in the working tree, uncommitted)

- **Where**: `serve/detect.py:1241-1255`. `POST /detections/from/{run_id}` calls `token_mode_error(settings.detect_token_mode, len(load_tokens()))` before the validations the tests target, and `lib/gh_client.load_tokens` reads `GITHUB_TOKENS` / `GITHUB_TOKEN` from the real environment. No test fixture clears or sets them.
- **Evidence**: CI run 47179438213 (2026-12-03, `ef87a28`): eight `tests/contract/test_detect_routes.py` start tests (`test_start_detection_creates_run_and_submits_runner`, `…_records_fast_mode_and_shows_it`, `…_rejects_empty_source_run`, `…_rejects_unknown_agents`, `…_validates_agents_against_the_submitted_pack`, `test_options_error_page_keeps_the_submitted_pack_and_selection`, `test_start_rejects_a_channel_the_pack_cannot_feed`, `test_start_stores_the_whole_roster_as_an_unfiltered_scan`) get `400` on Linux and Windows, because CI has no token and single mode needs one. All eight pass on the development machine, which has four. The golden snapshot of `/partials/detections/{id}/estimate` had the same dependency: it renders the configured token count ("spread over 4 tokens"), so it was captured with the developer's four real tokens and could never match in CI.
- **Fix (applied)**: an autouse fixture in `tests/contract/test_detect_routes.py` sets `GITHUB_TOKEN=test-token` and clears `GITHUB_TOKENS`; a new test, `test_start_single_token_detection_rejects_when_no_token_is_configured`, pins the 400 with no token; `tests/golden/conftest.py::golden_observations` pins four fake `GITHUB_TOKENS` while it renders, which reproduces the committed estimate snapshot exactly.

### T-2 · CI has been red since 2026-11-09 (C, new; fix in the working tree, not yet confirmed by CI)

- **Evidence**: `gh run list` shows 47 runs: the last green one is 2026-10-22, and all 16 since 2026-11-09 failed, on `main` and on branches. At `ef87a28` the failures are T-1's eight tests plus three that also fail locally: `test_compare_page_renders_the_upload_area_and_explains_the_csv` asserts `src="/static/compare.js"`, but the template now loads `compare.js?v=perf34`; `test_detect_export_forms_offer_csv_and_json` asserts copy (`<a href="/compare">Compare stacks</a> tab`) that `detect_detail.html` no longer contains; and `test_golden_endpoints_match_snapshots` reports drift in the detection-page snapshot. On top of the test failures, coverage is **91%**, below `fail_under = 93`, on both runners.
- **Effect**: the gates described in [12](12-quality-gates.md) are wired but not currently passing. `design/methodology.md` F-14 ("CI has never run (never pushed)") is also stale: CI first ran on 2026-10-02.
- **Fix (applied, uncommitted)**: T-1 fixed. The two stale assertions now check the current markup (`compare.js?v=` and the "Open in Compare stacks" button). The `compare` and `detections_run_id` snapshots were re-pinned after checking that their diffs are exactly the template changes from `4ff9612`/`f60d9a0`/`cec5084`; the OpenAPI pin is unchanged. Coverage was restored by testing code that had none: `orchestrator._lifecycle_projection` (the v2 family cards), the Compare stacks export (`runs._comparison_chunks` / `_integrated_row_cells`), `serve.detect._build_detection_token_pool`, the `hidden_ref` collector, `structured.declared_literal_paths` and the path/content predicates, the v2 PR-body rules, the v2 branch of `detect_files_local`, `_evidence_summary`, and the country-backfill route. Two dead functions were deleted (`analysis._agent_debut`, superseded by D4's robust debut, and `analysis._pearson`). Measured with no tokens and `GITCORPUS_REQUIRE_TEST_DB=1`: zero failures, and coverage of 92.88% on the last full run, projected to 93.16% with the final tests. Linux should come in about 0.15 points lower because `test_procguard.py` is Windows-only, leaving almost no margin over 93.00%.
