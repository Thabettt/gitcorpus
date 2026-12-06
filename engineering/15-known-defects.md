# 15 — Known defects, sharp edges and open questions

[← index](README.md) · [← 14 Decision ledger](14-decision-ledger.md) · [16 Constants index →](16-constants-index.md)

Everything here was found while tracing the code, run #166's stored data and the CI history for this bundle, or is recorded as open in the project's own findings notes. Each entry names the location, the evidence, the effect, and a fix direction. Entries marked **new** were not documented anywhere in the repository before this bundle.

Severity: **A** = wrong data in a stored result · **B** = misleading label or count · **C** = latent / edge case · **D** = design limit, by choice.

---

## Detection

### D-1 · `KeyError: 'path'` kills a whole repo's scan (A, new)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): both subscripts use `evidence.get("path")`; tests `test_detect_files_survives_multi_path_evidence` and `test_detect_files_local_survives_multi_path_evidence`. The 20 run-#166 repos were rescanned on 2026-12-05 as run 175 (import run 174; pack `2026-11-15`, code `e5f977e`, one token): no crash, 1 repo gone, 19 with signal and 17 with evidence of use. Run #166 itself is unchanged.

- **Where**: `detect/channels.py:306-312` (`hit_paths = sorted({hit.evidence["path"] for hit in hits if hit.evidence.get("source") == "tree"})`), fed by `detect/structured.py:494-497`.
- **Mechanism**: for a schema-v2 pack, `match_files` → `evaluate_file_rules` emits `{"source": "tree", "paths": [...]}` (plural) when a rule matches through more than one path — `relationship` rules (`same_stem`, `same_tree`) and multi-clause `allOf`. The subscript raises `KeyError`, which none of `detect_files`'s `except` clauses catch (`RequestFailed`, `PartialResultsError`, `ThrottledError`, `httpx.HTTPError`), so it escapes `_scan_repo`; `run_detection` turns it into `_failed_scan` — **every channel of that repo is lost**, not just `file`.
- **Evidence**: run #166, 20 repos with `detection.notes == ["KeyError: 'path'"]` and `channels == {}` (e.g. `microsoft/mxc` ★1,395, `shanselman/winget-tui`, `bootc-dev/bcvk`, `vfarcic/dot-agent-deck`, `zircote/rlm-rs`, `antithesishq/snouty`). They are counted in `repos_unavailable` (219).
- **Also exposed: git and hybrid runs.** `detect/local_channels.py` built `probe_order` / `probe_paths` with the same `hit.evidence["path"]` subscript over `source == "tree"` hits (now `local_channels.py:121` and `:166`, guarded by `evidence.get("path")`), so a v2-pack git scan of the same repos would have crashed the same way (git runs #99/#101 used v1 packs, which never emit `paths`).
- **Fix**: use `hit.evidence.get("path")` and skip `None` (the `hit_paths` list is only used for v1 content probing anyway), or normalise multi-path evidence to also carry its first path. Add a unit test with a `same_stem` rule. Rescan or rebuild the 20 repos.

### D-2 · Stale stored default branch is reported as "repo not found" (B, new)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): a tree 404 with a stored ref retries once at the live default branch, and later calls use that ref (`test_detect_files_retries_a_stale_stored_branch_at_the_live_default`).

- **Where**: `detect/orchestrator.py:172` passes `candidate["default_branch"]` (from the mutable `repos` mirror) as `ref`; `enrich/trees_first.fetch_tree` requests `GET /git/trees/{ref}?recursive=1`; `detect_files` maps *any* `RequestFailed(404)` to `status="unavailable", note="repo not found", failure_kind=NOT_FOUND` (`channels.py:430-436`).
- **Evidence**: run #166, 20 repos whose only note is `file: repo not found` while `author`, `pr_metadata`, `issue` … are `ok` and `total_commits` is in the hundreds/thousands (e.g. `CellScript-Labs/CellScript` stored branch `0.31`, `apollohg/react-native-rich-text-editor` `v1`, `gold-silver-copper/grift` `pure`). The history channel walks `object(expression: "HEAD")` and never sees the problem; only the tree fetch uses the stored name. Because `NOT_FOUND` is identity-retryable, each of these repos was retried on all four pool identities before giving up.
- **Effect**: file evidence missing for 20 live repos; they inflate `repos_unavailable` and are labelled as gone.
- **Fix**: fetch the tree at `HEAD` (or read `defaultBranchRef.name` from the history query, which already requests it) instead of the stored name; on a tree 404 with a non-null ref, retry once with `ref=None` (which discovers the live default branch via `GET /repos/{o}/{r}`).

### D-3 · Pack `2026-11-15` builder bugs (A — fixed in `2026-12-01`; the run #166 rebuild is superseded by a confirmatory re-run, [06 §6.10](06-trace-packs.md))

Adjacent/watch families filed under `family_id = 'aider'` (429 repos, 381 misfiled), `.cursorrules` and OpenHands paths under two lifecycles, six compatibility twins, 13 retired-family rules written as `legacy`. Full account and the expected rebuilt numbers: [06 §6.10](06-trace-packs.md). The planned `scripts/rebuild_run.py` does not exist yet.

### D-4 · `currently_configured` depends on hit order (C, documented 2026-11-29)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): each configuration hit is judged on its own currency (`test_legacy_configuration_after_current_activity_is_not_currently_configured`).

- **Where**: `detect/orchestrator.py:616-618` — `currently_configured` checks the family card's *running* `current_presence`, not the hit's own flags, so a configuration hit processed before the first current-presence hit does not set it.
- **Evidence**: the 2026-11-29 trial found no affected repo before or after the `2026-12-01` corrections.
- **Fix**: evaluate `semantics == "configuration" and hit.is_current and hit.metric_eligibility.get("current_presence")` per hit ("a separate small commit, with a test, and it changes no numbers").
- **The direction that can go wrong** (added 2026-12-05). A configuration hit that is itself current and eligible sets `current_presence` on the same pass, so it is never missed. The wrong case is the reverse: a **non-current** configuration hit (a legacy or retired file) processed *after* any current hit of the same family marks the family "currently configured". Run #166: **0 of 14,123** configured (repo, family) pairs lack current configuration evidence. File hits are processed first, so the case doesn't arise in practice; it stays latent.

### D-5 · `partial_channels` shows one note per channel, not the reason a run is partial (B, new)

- **Where**: `_fold_summary` uses `partials.setdefault(key, note)` and only collects channels whose status is `partial` — never `unavailable` — while `run_detection` marks the run partial if *any* channel of any repo is `partial` **or `unavailable`**, or any repo crashed.
- **Evidence**: run #166's summary shows only `{"file": "content AGENTS.md: content exceeds 131072-byte cap"}`, but the run is partial because of 179 dead repos, 20 stale-ref repos, 20 crashed scans and 28 capped files. The 2026-11-29 note likewise describes #166 as "`partial` (1 incomplete shard)" — the `incomplete_shards = 1` column is a boolean, not a shard count (see D-6).
- **Fix**: store per-cause counts (`unavailable_repos`, `crashed_repos`, `partial_by_channel: {channel: count}`) alongside the first note.

### D-6 · `runs.incomplete_shards` means "partial" for detect runs (B)

`execute_run` writes `incomplete_shards = 1 if payload.incomplete else 0` for every run kind (`serve/executor.py:589`). For a find run it reads like a shard count and is not one either. Rename or document; consoles and docs that print "1 incomplete shard" for a detection are misreading a boolean.

### D-7 · `experimental` adoption level is unreachable at the default window (B, new)

`adoption_level` (`attribution.py:404`): `experimental` iff `0 < ratio < 0.01`. With `windows.commits = 100` (API) or `clone.depth = 100` (git), at most 100 eligible commits exist, so the smallest non-zero ratio is 0.01 → `limited`. Run #166: 0 repos `experimental`. History matters when reading older runs: until commit `7e4ce6f` (2026-10-19, "classify zero-AI repos as none") a ratio of exactly `0.0` was labelled `experimental`, which is why git run #99 shows 6,540 `experimental` repos — every one with `commit_ratio = 0.0` — while run #101 (same corpus, after the fix) shows 9,906 `none` and no `experimental`. Either document the level as "only with windows > 100" or define levels on counts for small windows.

### D-8 · Summary `agents` / `channels` are hit counts (B — documentation hazard)

`result_summary.agents["Claude Code"] = 447,360` is a count of scored *hits*, not repos ([07 §7.8](07-api-detection.md)). The 2026-11-29 note had to warn that "`Aider: 611` counts evidence rows, not repos". Rename to `agent_hits` / `channel_hits` in a future summary schema or add repo counts next to them.

### D-9 · Tree ref is interpolated into the URL path unencoded (C)

`trees_first.fetch_tree` builds `/git/trees/{ref}?recursive=1` with the raw branch name. `/` inside branch names works (live-verified), but a branch containing `#`, `?` or `%` would be truncated or misparsed by URL handling. `_raw_text` quotes `ref` in the query string; the tree path does not. Quote with `safe="/"`.

### D-10 · Result `detections.csv` in the bundle is a point-in-time file (D)

The bundle's `detections.csv` is written once at run end; exports never serve it for detect runs — they regenerate from the database (`docs/development-log.md`, 2026-10-18) because cached bundle files went stale-by-schema. The file is kept as part of the frozen bundle; treat the DB as authoritative.

### D-11 · API crashes are "unavailable" but never "failed" (B, new)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): crashed scans get `failure_class="fatal"` (`test_crashed_scans_are_classed_as_fatal`).

Before the fix, `detect/orchestrator.py` called `_failed_scan(candidate, exc)` without a `failure_class` (now `orchestrator.py:1143` passes `failure_class="fatal"`), so the 20 crashed repos of run #166 have `failure_class = null`. The analysis `failed` total (`detection->>'failure_class' IS NOT NULL`, `serve/analysis.py::_totals`) therefore reports **0** for a run in which 20 scans raised; the repo CSV's `failure_class` column is blank for them. Git runs classify every failure (`dead`/`transient`/`local`/`fatal`). Fix: pass `failure_class="fatal"` (as `git_orchestrator._settle_scan` already does for its own crash path).

### D-12 · The pool's cost profile under-prices v2 PR queries (C, new)

`detect/token_pool.cost_profile` and `detect/estimate._GRAPHQL_GROUPS` price the PR query at 3 points. Run #166's points ledger (`bundle.json → field_stats.points`) shows **72,424 points over 18,118 PR responses ≈ 4.0 each** — v2 packs add `reviews(first: 50)` to the query. Total GraphQL spend was 126,799 points against an estimated 106,542 (+19%). #166 never got within 1,500 points of the reserve after its first window, but only because GitHub kept two GraphQL counters per token, each seeing about half the spend ([13 §13.5](13-run-166-walkthrough.md), re-measured 2026-12-06). With a single counter the run would have been quota-bound at ≈ 7 points per repo, and the pacer and the quota estimate would both be optimistic by ≈ 17–19%. The pacer then stalls at the reserve until reset rather than overspending. Fix: price the PR group by pack schema (3 for v1, 4 for v2) or read the measured `rateLimit.cost` back into the pacer.

### D-13 · `Range` does not cap content downloads (C, new)

`channels._raw_text` sends `Range: bytes=0-{limit-1}` and treats `206` as "over the cap". Run #166's audit log has **zero** `206` responses among 46,770 file-phase calls: the raw-contents endpoint returned whole files, and all 28 cap violations were caught by the post-download length check in `_probe_content`. The cap protects the parsers, not the network. Document it, or check `Content-Length` before reading the body.

### D-14 · The GitLab collector forwards its token across redirects (C, new)

`detect/gitlab.py:27-32` builds one `httpx.Client` with `follow_redirects=True` and puts `GITLAB_TOKEN` in a client-wide `PRIVATE-TOKEN` header. On a redirect to another origin, httpx strips only `Authorization` (`httpx/_client.py:_redirect_headers`), so `PRIVATE-TOKEN` goes to the redirect target too. `GITLAB_API_URL` may also be any URL, `http://` included. The GitHub client does the opposite: credentials only to `https://api.github.com`, and every redirect re-checked ([02 §2.2](02-github-transport.md)). The path runs only for run items whose `virtuals.forge` is `gitlab` ([07 §7.5](07-api-detection.md)), so no run in this bundle touched it. Fix: `follow_redirects=False` with a same-host check like `gh_client`'s, and refuse a non-HTTPS base URL when a token is set.

### D-15 · An `exists: false` content predicate can never match (C, new)

`detect/structured.py:_predicate_matches` first checks `bool(predicate["exists"]) != exists` and then returns `False` whenever the path is missing (`if not exists: return False`). So a predicate that asks for a key to be *absent* passes the first check and fails the second, every time. No frozen pack uses it today (all 54 `exists` predicates across `packs/` are `true`), so no stored result is affected. It would bite the first rule written as "configured without X". Fix: return `True` right after the `exists` check when `exists` is false and the predicate asks for nothing else. Add a test for that case.

### D-16 · Adjacent and watch families count toward "with signal" (B, new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): `Pack.headline_family_ids()` limits the headline to `active` and `legacy-only` families; the rest are listed in `other_current_families`.

- **Where**: `detect/orchestrator.py:638`. `_lifecycle_projection` builds `current_families` from every family with current presence, and `_repo_document` uses that list as `agents`. Nothing filters by family category, so adjacent and watch families (Serena, SpecKit, Rulesync, Taskmaster, ChatGPT, …) count like coding agents.
- **Evidence**: run #166 has **26 repos** "with signal" only through adjacent or watch families, and 385 carry at least one. This contradicts the stated rule "detect broadly, count narrowly" ([06 §6.9](06-trace-packs.md), [14 §14.5](14-decision-ledger.md)). X-1 records the same gap in the comparison CSV.
- **Effect**: `repos_with_signal` is 26 too high (+0.15 pp on Rust), and family views include non-agents.
- **Fix**: compute the headline's families from coding-agent categories only, and keep the others visible in their own list. The filter works on family ids, so it needs correct filing: under `2026-11-15` the misfiled adjacent rows carry `family_id = 'aider'` and still count (D-3).

### D-17 · AI code review alone makes a repo an adopter (B, new 2026-12-05; definition decided 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): review evidence no longer makes a headline family; `review_only_families` per repo and `repos_review_only` / `repos_any_ai` in the summary.

- **Where**: review-participation rules (agents' review accounts as PR reviewers or commenters, on `pr_metadata` and `issue`) are current-presence-eligible, so `current_families` and `repos_with_signal` include them. This is separate from the `bot` channel, which holds only CI and release bots (Dependabot 2,994 repos, github-actions 1,567, Renovate 285), all rejections.
- **Evidence**: run #166 has **244 repos (1.4 pp)** whose only counted evidence is AI review: CodeRabbit 120, Codex review 95, Gemini Code Assist 23, Copilot 11, Jules 7, Sourcery 7.
- **Effect**: since the 2026-12-05 decision ([14 §14.9](14-decision-ledger.md)), the headline is coding-agent adoption, so the code counts 244 repos the definition excludes. With D-16, Rust goes from 12,974 (73.1%) to **12,704 (71.5%)** under the `2026-12-01` family filing; replaying the stored `2026-11-15` rows gives 12,730, because that pack files adjacent families under `aider`. The code's own review-only count is 246: two more repos have only review and adjacent evidence. Review evidence also acts as "corroboration" in single-source checks. Codex review hides 365 repos whose only coding-agent Codex evidence is a `codex/` branch (1,721 → 2,086).
- **Fix**: the headline's families skip `review_participation` evidence. Exclude the evidence, not the family: a repo with Codex review and a Codex-authored commit still counts. Add an "AI code review only" line to the summary and the analysis panel. Until the code changes, this file and [07 §7.8](07-api-detection.md) describe the current count.

### D-18 · `.gitignore` lines are matched as file paths, not parsed as gitignore (B, new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`). One function, `detect/gitignore.py:gitignore_evidence`, serves API and git mode and matches each `.gitignore` twice:
- **as the old matcher did**, every non-comment line read as a path. Those (rule, line) pairs keep counting, so parsing alone never changes the headline;
- **as parsed patterns**: a leading `/` or `**/` stripped, `x` and `x/` both tried, `x/*` read as the folder, `a/**/b` as `a/b`, `dir/*.lock` reduced to its folder, and `!x` read as the path it names. A pair found only here (`/.cursor`, `.cursor`, a negated tool file) is stored with `normalized_only` and held out of current presence until labelling measures it.

Every hit carries its raw `line` and a `gitignore_class`: `folder`, `instruction_file`, `tool_artifact`, `negation` or `pattern` (a wildcard with no fixed path). Every line keeps its own hit, even when two lines name one path. A hit kept only through the old reading is marked `raw_line_match`.

*Correction (5 Dec):* the first version of this fix ran the old matcher only on lines the parser accepted. That dropped `!` lines and wildcard lines, and rules the parsed form no longer matched (`.cursor/*` → `.cursor/` lost `cursor.project`). Replaying run #166's 10,517 stored `.gitignore` pairs, it lost 380 pairs in 320 repos, 3 of them headline repos, while this entry claimed nothing changed. The current version loses 0 pairs and counts 0 new ones. Of the counted hits, 178 are `negation` and 4 `pattern`. `tests/unit/test_gitignore_lines.py::test_parsing_alone_never_changes_what_counts` pins this on 30 real run #166 lines.

Held-back hits get their own labelling stratum (L-7 below). Which classes count is decided after labelling.

- **Where**: `detect/channels.py:265-279` passes each non-comment `.gitignore` line straight into `match_files` → `evaluate_file_rules`, as if it were a repository path.
- **Evidence** (tested on pack `2026-11-15`):
  - `.cursor/` matches `cursor.baseline.file.cursor`, but `.cursor` and `/.cursor` match nothing, though all three ignore the same folder.
  - `.cursor/*` matches **two** rules (`cursor.baseline.file.cursor`, `cursor.project`).
  - `!.claude/settings.json` (un-ignoring a file, so the team commits it) never matches.
  - Only the root `.gitignore` is read.
  - Every matched line carries its rule's full semantics, so an ignored folder name counts as current configuration, like a committed file.
- **What run #166 matched**: a mix of kinds.
  - Bare folders: `.claude/` 2,671 repos, `.codex/` 507, `.cursor/` 458.
  - Instruction files: `CLAUDE.md` 1,143.
  - Files a tool creates while running: `.claude/settings.local.json` 504, `.claude/worktrees/` 308, `.claude/scheduled_tasks.lock` 166.
- **Effect**: recall depends on how a maintainer spells the line. Some repos get duplicate rows. Template boilerplate (multi-tool ignore blocks) weighs the same as deliberate local-use evidence. Under the narrow headline, 1,073 repos rest on `.gitignore` evidence alone.
- **Fix**: parse gitignore syntax: strip a leading `/`, treat `x` and `x/` alike, handle `!` and simple globs. Record each line's class (tool artifact, instruction file, bare folder). Decide each class's eligibility from measured precision, not before.

### D-19 · Traces the repo didn't make count as the repo's adoption (B, new 2026-12-05; unmeasured)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): PR evidence carries `pr_cross_repository` and `pr_author_association`; the document counts `signal_commits_before_repo_created` (`null` when the signal commits carry no dates, never 0). Headline rules for both are not changed yet: the labelled sample's `origin` field decides.

- **Where**: the PR query (`detect/channels.py`, [07 §7.6](07-api-detection.md)) requests neither `isCrossRepository` nor `authorAssociation`. Commit evidence isn't checked against the repo's creation date.
- **Evidence**:
  - A `codex/` branch on an outside contributor's fork PR counts as the repo adopting Codex.
  - Imported history counts too: the October false-positives work found 19 run-#99 repos whose matched commits predate the repo itself (for example `lmdb-zero`, created 2025-09-14, with 2016–2017 commits).
- **Effect**: "the repo adopted X" overstates "someone used X on this repo" by an unknown amount.
- **Fix**: fetch `isCrossRepository` and `authorAssociation`, which are cheap fields on the existing PR query, and store them in PR evidence. Flag commits dated before `repo_created_at`. Until then, a labelled sample can estimate the share.

### D-20 · No scan-time snapshot ID for file evidence (C, new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): in API mode file results carry `tree_sha` and `tree_ref` (kept for truncated trees too); in both modes history carries `head_oid`; the document stores them as `snapshot`. Git mode records no tree SHA yet.

- **Where**: `enrich/trees_first.fetch_tree` receives the tree response (which carries its `sha`), but `FilePresence` keeps only paths and `truncated`. `.gitignore` is read by branch name too.
- **Effect**: file and `.gitignore` evidence can't be pinned to the exact tree the scan saw. Labelling and replication have to reconstruct it from history at the scan date, and a rewritten branch breaks that.
- **Fix**: store the tree SHA (and the HEAD oid the history query walked) in the repo document.

### D-21 · Instruction-file excerpts aren't e-mail-redacted (C, new 2026-12-05)

**Status:** Fixed on branch `fix/redaction-and-blind-sheets` ([PR #7](https://github.com/Thabettt/gitcorpus/pull/7), merged into `main` 2026-12-05 as `174af16`): content snippets are redacted when they're built, and `redact_span` first widens any address the snippet's edge cuts through, so a partial address such as `jdoe@example` can't slip past the pattern. Found while fixing: commit-message excerpts (`_snippet`) sliced before redacting and had the same edge case; they now use `redact_span` too. Tests in `test_detect_content_attribution.py` and `test_detect_attribution.py`. Stored data is clean: no excerpt in runs #166 or #175 holds an `@` outside `<email>`. The pre-export scan below is still a recommendation.

- **Where**: `detect/content_attribution.py` builds `ContentSignal` snippets from `AGENTS.md`-style files (`title[:160]`, `window[:160]`, lines 264 and 284). `channels.py` and `local_channels.py` store them as the `content` evidence `snippet` without calling `redact_emails` (`detect/attribution.py:378`), which commit-message and footer excerpts go through.
- **Effect**: an instruction file that names a maintainer's address near a matched cue would put that address into `detection_evidence`. That breaks the redaction contract (09) and the ethics statement. Run #166 is unaffected: it ran in fast content mode and stores no such excerpts. A scan of its evidence finds e-mail-like strings only in agent co-author identities (288,516 rows, every one created by an agent-identity rule).
- **Fix**: pass content snippets through `redact_emails`, with a test that a snippet holding an address stores `<email>`; scan stored evidence for addresses before any export.

## Runtime

### R-1 · One executor thread serialises everything (D)

Ruling R30. A 5 h 40 m detection blocks every other run and every `GET /vsearch/repos` cache miss (priority 0 only beats *queued* runs). By design for a single-operator tool; the README lists it under "Known operational constraints".

### R-2 · Restarting the server orphans the running job (D)

`recover_orphaned_runs` marks queued/running rows `failed: orphaned`. API detections do not checkpoint, so a restart throws away hours of work — runs #164 (3 h) and #165 (2 h 56 m) on corpus #87 were both lost this way on 2026-11-15 before #166 succeeded. Git/hybrid detections keep clean per-repo checkpoints and resume.

### R-3 · Parallel shard flushes could collide on a new owner (C, new 2026-12-05)

**Status:** Fixed on `main` (2026-12-05, `dc2804e`; CI green on it): `_upsert_owners` takes a transaction-level advisory lock (`pg_advisory_xact_lock`) first, so owner upserts run one at a time. Test `test_owner_upserts_wait_for_each_other`.

- **Where**: `store/upserts._upsert_owners` reads which owners exist, then inserts the rest with `ON CONFLICT (id)`. Discovery shards flush in parallel threads (`discover/pipeline.run_search_discovery`), and one owner can have repos in several date shards.
- **Evidence**: CI run 47549712215 (commit `c8b601d`, docs only) failed on Linux in `test_planner_targets_created_windows_from_the_page_budget` with `UniqueViolation` on `owners_login_key`, raised from `_upsert_owners`. Two flushes both saw the owner as new; the second insert hit the non-arbiter `login` index. It didn't reproduce locally in 60 rounds of 12 simultaneous flushes, so the test pins the lock rather than the race.
- **Effect**: an unhandled error ends the whole discovery run.

## Packs and precision (open research questions, not bugs)

- `.gitignore` lines count as configuration evidence: 79 of 155 `.cursorrules` matches and 18 of 20 sampled single-source `.cursor/` repos in #166 are `.gitignore` lines, often boilerplate lists — "the largest open precision issue" (2026-11-29 note).
- Weak single-source rules: `AGENT.md` → Amp (0/30 supportive), `memory-bank/`/`memory_bank/` → Cline (0/26).
- `codex/` branch alone: 1,721 repos rest on it for Codex when review counts as corroboration, and **2,086** under the narrow headline (D-17). The spot audit found 5 of 25 explicit.
- No per-rule precision for 223 of 516 positive rules; lifecycle of 321 rules never source-checked.
- The pack's own confidence fields don't flag the weak rules: `codex.branch` and `amp.baseline.file.agent-md` are both `strong` with collision risk `low`. Measured precision has to come from labelling (see "Labelling tool" below), not from these fields.
- Products within a family are not separable for most families (Claude Code 2.3% attributable).

## Labelling tool (`scripts/trace_pack_validation_sample.py`)

First used on 2026-12-05, for the cluster's Rust `codex.branch` pilot: `draw` (run #166, a NIST-beacon seed) and `audit --sizes V=20,D=5`, at `e5f977e`, written outside this repo; redrawing reproduces the files byte for byte. `score`, `agree` and `apply` have not run yet, and there is still no `packs/validation/` folder. The pilot predates the L-8 fix and built its own opaque sheets. The defects below were found before that first use. A revised labelling protocol was written outside this repo on 2026-12-05, in the dissecting-literature analysis. It keeps the tool's `draw` / `score` / `apply` round trip, its Wilson gate and its 60-row strata, and needs the fixes below.

### L-1 · `apply` keeps only the last stratum's precision for each rule (C, certain on first `apply`; new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`) (`tests/unit/test_labelling_sampler.py`).

- **Where**: `apply_scores`, `by_rule[rule_id] = item` (line 195), with strata scored in name order.
- **Mechanism**: one rule can sit in several strata. `claude.project-tree` matches committed files (2,695 repos in run #166) **and** `.gitignore` lines (4,610). `draw` puts those in `Claude Code|file` and `Claude Code|file:gitignore`, so whichever stratum is scored last overwrites the other.
- **Effect**: the most-used file rules would get the `.gitignore` precision (or the reverse) written into the next pack's `confidence.class`.
- **Fix**: key validation by (rule, evidence source), or have packs treat `.gitignore` matches as their own rules. Refuse to `apply` when a rule has more than one stratum.

### L-2 · A pooled stratum's precision is written as every member rule's own (B, new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`).

`apply_scores` gives each rule in a stratum's `rule_ids` that stratum's figure, including the pooled `other|<channel>` strata. A good rule pooled with a bad one inherits the bad figure. Fix: write pooled results as `pooled` validation, never as the rule's measured precision.

### L-3 · `unsure` silently leaves the denominator (B, new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`).

`score_sheet` counts only `TP` and `FP` (line 145), so marking a hard case `unsure` raises precision. Fix: report precision with `unsure` excluded *and* counted as false.

### L-4 · `draw` samples a population the headline doesn't count (B, new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): named strata from a frozen `--groups` file, split single-source/corroborated; families filtered by *name* (correct even under the `2026-11-15` misfiling); review evidence enters only strata marked `review` and never corroborates; audit-only strata draw a small sample; the manifest carries `run_id` and `pack_version`.

- **Where**: the filter is `repository_presence` (lines 80–87).
- **Evidence**: on run #166 the design yields 62 strata and 2,990 rows. Its top-10 families include `Generic` (6,728 repos, never scored, [07 §7.7](07-api-detection.md)) and Serena (adjacent).
- **Fix**: sample current-presence evidence of coding-agent families, without review participation (D-17).

### L-5 · Rater links don't lead to the evidence (B, new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): per-channel locations and blind, shuffled rater sheets.

- **Where** (before the fix): `github_url` sent file rows to `blob/HEAD/<path>`, which moves with the branch. It was replaced by `location()` in the sampler.
- **Mechanism**: for `.gitignore` rows the "path" is the ignored entry (for example `.claude/`), so the link 404s or opens the wrong thing.
- **Fix**: permalinks per channel. Send `.gitignore` rows to `.gitignore` itself at a commit, branch rows to their PR, and propagated `pr_metadata` rows to the source PR.

### L-6 · No audit trail for raters (C, new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): beacon-pulse seeds; rater sheets with ID and time columns; `agree --manifest` reports agreement per group, a population-weighted overall, the per-stratum screen (at most one disagreement, no single-source flip) and the decoy trigger; `score` breaks `.gitignore` strata down by line type; `audit` draws the engineered human audit (50 vague, 25 headline, 10 clear-cut, 15 decoys; `--sizes V=20,D=5` for the pilot) with dated links.

Fixed default seed (`20261115`); no rater IDs, timestamps, κ or negative controls; one row per (repo, family) across all of a family's channels. Fix: a seed published after the protocol is frozen, rater and time columns, and an agreement report.


### L-7 · Held-back evidence could never be labelled (new 2026-12-05)

**Status:** Fixed on branch `fix/measurement-and-labelling` (PR #6, merged into `main` 2026-12-05 as `afd01f3`). `draw` also reads `.gitignore` hits stored with `normalized_only` and puts them in their own stratum, `gitignore-held-out`, 20 items, split by line type. They never corroborate other evidence. `score` reports the stratum on its own line with gate `held-out`, and `apply` leaves rules alone for it. Its result decides whether those spellings start counting.

- **Where**: `draw_candidates` selected only current-presence evidence, and D-18 holds parser-only finds out of current presence.
- **Effect**: "held out until labelling measures them" could never resolve, so those spellings would stay uncounted for good.

### L-8 · Rater sheets can reveal the stratum and the decoys (B, new 2026-12-05)

**Status:** Fixed on branch `fix/redaction-and-blind-sheets` ([PR #7](https://github.com/Thabettt/gitcorpus/pull/7), merged into `main` 2026-12-05 as `174af16`): `rater-sheet` gives each rater opaque ids (`R001`…) and writes the mapping with `--key-out`; `unblind` and `agree --key` map ids back per rater; `audit` warns when only decoys have a link shape. Tests in `test_labelling_sampler.py`. The Rust pilot was drawn before the fix and used its own opaque ids; its link shapes still give the decoys away.

- **Where**: `allocate` builds item IDs as `<stack>:<stratum>:<substratum>[:<line class>]:<n>`, and `audit_sample` names decoys `<stack>:D:<n>`. `rater_sheet` shows `item_id` to the rater. Separately, each item's `where` link has its channel's shape: a branch item links to its PR, a decoy (a `Generic` file) to the file's history at the scan date.
- **Effect**: a rater can read the stratum, whether an item is single-source or corroborated, and which items are decoys. That breaks the blinding the protocol requires (labelling protocol §7) and that L-5 meant to provide. In an audit drawn from a single channel, link shape alone gives the decoys away: in the Rust pilot all 20 real items link to PRs and all 5 decoys to commit histories.
- **Workaround**: the pilot's sheets use opaque IDs (A01…, H01…, T01…) with a separate key file (`thisisjustthebeginning/dissecting-literature-analysis/pilot/`). The link shapes were left as they are, so the pilot's decoy result is reported as weak.
- **Fix**: give sheets opaque IDs and write the mapping to a key file beside the manifest, with a test that no sheet ID contains a stratum, sub-stratum or `D`. Check that every decoy link shape also occurs among the real items (true once an audit includes file strata), or the decoys can be told apart.

## Exports

### X-1 · Comparison CSV columns that do not mean what their names say (B, new)

**Status:** Partly fixed on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`): an unknown `history_complete` is now blank. The column renames are not done.

`serve/runs.py::_integrated_row_cells`: `agents_found` / `agent_count` are filled from `document.agents` — for schema-v2 runs that is "families with **current** presence", not every family ever observed (the local variable is even named `ever_observed`); `created_at` is a second copy of `first_signal_at`; `oldest_scanned_commit_at` is always written blank although the document carries it; `history_complete` prints `false` when the value is unknown (`None`); `is_active_last_90d` and every `*_days_ago` column are relative to the moment of export, so two exports of the same run differ. Adjacent and watch families are included in `agents_found` / `agent_count` (the "count narrowly" rule is not applied). Fix: rename or fill from the right fields, emit blank for unknown, and add an `exported_at` column.

### X-2 · Detection windows are not adjustable from the console (B, new)

`POST /detections/from/{run_id}` (`serve/detect.py:1174`) always submits `windows = {commits: 100, prs: 100, issues: 100}`. `parse_detect_spec` accepts 1–1,000 and the README and `docs/detection-tiers.md` describe the windows as adjustable per run, but no form field or JSON route sets them. Only `clone.depth` (1–5,000) is adjustable. Either add the controls or correct the docs.

### X-3 · Bundles never carry raw upstream JSON (B, new)

- **Where**: `serve/executor.py:48` declares `RunPayloadItem.raw: dict | None = None`, and `_bundle_item` (`executor.py:122-123`) writes `item.raw` when it is set, otherwise `_snapshot_item(item)`. None of the four constructors sets `raw`: `serve/runner.py:847` (find), `serve/app.py:291` (import), `detect/orchestrator.py:1241` (API) and `detect/git_orchestrator.py:1180` (git/hybrid).
- **Effect**: every bundle item is a run-item snapshot, the same columns as `run_items` (plus the `detection` document for detect runs). The README promises otherwise: Stage 9 says the run persists "the raw upstream JSON per repo", and the glossary, the comparison table and `PRODUCT.md` all speak of raw upstream responses or evidence. A study that cites the bundle as its "raw layer" has the normalised snapshot, not GitHub's response.
- **Fix**: either have the hydration path keep the GraphQL node per repo in `raw` (bundle size grows, chiefly for find runs), or correct the four doc passages to say "snapshot".

## Tests and CI

### T-1 · Tests depended on the developer's GitHub tokens (C; fixed in `4d5453b`, merged in PR #5)

- **Where**: `serve/detect.py:1242-1256`. `POST /detections/from/{run_id}` calls `token_mode_error(settings.detect_token_mode, len(load_tokens()))` before the validations the tests target, and `lib/gh_client.load_tokens` reads `GITHUB_TOKENS` / `GITHUB_TOKEN` from the real environment. No test fixture clears or sets them.
- **Evidence**: CI run 47179438213 (2026-12-03, `ef87a28`): eight `tests/contract/test_detect_routes.py` start tests (`test_start_detection_creates_run_and_submits_runner`, `…_records_fast_mode_and_shows_it`, `…_rejects_empty_source_run`, `…_rejects_unknown_agents`, `…_validates_agents_against_the_submitted_pack`, `test_options_error_page_keeps_the_submitted_pack_and_selection`, `test_start_rejects_a_channel_the_pack_cannot_feed`, `test_start_stores_the_whole_roster_as_an_unfiltered_scan`) get `400` on Linux and Windows, because CI has no token and single mode needs one. All eight pass on the development machine, which has four. The golden snapshot of `/partials/detections/{id}/estimate` had the same dependency: it renders the configured token count ("spread over 4 tokens"), so it was captured with the developer's four real tokens and could never match in CI.
- **Fix (applied)**: an autouse fixture in `tests/contract/test_detect_routes.py` sets `GITHUB_TOKEN=test-token` and clears `GITHUB_TOKENS`; a new test, `test_start_single_token_detection_rejects_when_no_token_is_configured`, pins the 400 with no token; `tests/golden/conftest.py::golden_observations` pins four fake `GITHUB_TOKENS` while it renders, which reproduces the committed estimate snapshot exactly.

### T-2 · CI was red from 2026-11-09 to 2026-12-03 (C; fixed in PR #5, green since 2026-12-04)

- **Evidence**: `gh run list` shows 47 runs: the last green one is 2026-10-22, and all 16 since 2026-11-09 failed, on `main` and on branches. At `ef87a28` the failures are T-1's eight tests plus three that also fail locally: `test_compare_page_renders_the_upload_area_and_explains_the_csv` asserts `src="/static/compare.js"`, but the template now loads `compare.js?v=perf34`; `test_detect_export_forms_offer_csv_and_json` asserts copy (`<a href="/compare">Compare stacks</a> tab`) that `detect_detail.html` no longer contains; and `test_golden_endpoints_match_snapshots` reports drift in the detection-page snapshot. On top of the test failures, coverage is **91%**, below `fail_under = 93`, on both runners.
- **Effect**: the gates described in [12](12-quality-gates.md) are wired but not currently passing. `design/methodology.md` F-14 ("CI has never run (never pushed)") is also stale: CI first ran on 2026-10-02.
- **Fix (applied in `4d5453b`, `62d2f09`, `918a789`; merged in PR #5; CI run 47255311405 green on 2026-12-04)**: T-1 fixed. The two stale assertions now check the current markup (`compare.js?v=` and the "Open in Compare stacks" button). The `compare` and `detections_run_id` snapshots were re-pinned after checking that their diffs are exactly the template changes from `4ff9612`/`f60d9a0`/`cec5084`; the OpenAPI pin is unchanged. Coverage was restored by testing code that had none: `orchestrator._lifecycle_projection` (the v2 family cards), the Compare stacks export (`runs._comparison_chunks` / `_integrated_row_cells`), `serve.detect._build_detection_token_pool`, the `hidden_ref` collector, `structured.declared_literal_paths` and the path/content predicates, the v2 PR-body rules, the v2 branch of `detect_files_local`, `_evidence_summary`, and the country-backfill route. Two dead functions were deleted (`analysis._agent_debut`, superseded by D4's robust debut, and `analysis._pearson`). Measured with no tokens and `GITCORPUS_REQUIRE_TEST_DB=1`: zero failures, and coverage of 92.88% on the last full run, projected to 93.16% with the final tests. Linux should come in about 0.15 points lower because `test_procguard.py` is Windows-only, leaving almost no margin over 93.00%.


### T-3 · A pool test waited ~17 minutes on token pacing (C, new 2026-12-05)

- **Where**: `tests/unit/test_detect_orchestrator.py`, the `_GRAPHQL_HEADERS` / `_RATE_LIMIT` fixtures and the `/user` handler of `_pool_account_deps`, which sent a rate-limit reset of `4102444800` (2100-01-01).
- **Effect**: `DetectionTokenPool._resource_interval` spreads the remaining budget over the time to reset; with a reset ~73 years away the rate hits its floor (0.001/s), so each identity is paced ~1,000 s between dispatches. `test_pool_marks_a_repo_unavailable_only_after_every_account_misses` needs five leases on four identities, so its fifth lease waited ~1,000 s. The test passed, but slowly (most of the ~25-minute suite and of CI's 24 min), and looked like a hang under a watcher. Production is unaffected: GitHub's reset is always within the hour.
- **Status:** Fixed on branch `fix/measurement-and-labelling` (PR #6, merged into `main` 2026-12-05 as `afd01f3`): the fixtures send a reset one hour ahead, as GitHub does; the test takes ~1 s. `tests/unit/test_detect_token_pool.py` still uses the far-future reset in tests that need only one lease per identity.