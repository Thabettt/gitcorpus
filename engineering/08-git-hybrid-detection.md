# 08 — Git and hybrid detection

[← index](README.md) · [← 07 API detection](07-api-detection.md) · [09 Persistence & exports →](09-detection-persistence-and-exports.md)

Run #166 used the API. The same corpus (#87) was scanned twice before with the **git** method — runs #99 (pack `2026-10-14`) and #101 (pack `2026-10-19`) — and the git pipeline is where most of the project's systems engineering went: process containment, a reimplementation of `git rev-list` ordering inside one `cat-file` pipe, a failure taxonomy, a fleet circuit breaker, two-lane admission for "monster" repos. This file explains that machinery and the hybrid variant that bolts one GraphQL query per repo onto it.

Code: `detect/git_orchestrator.py`, `detect/gitio.py`, `detect/repo_walk.py`, `detect/local_channels.py`, `detect/pr_sidecar.py`, `detect/phase_metrics.py`, `detect/breaker.py`, `enrich/cloner.py`. Docs: `design/detection-options.md`, `design/detection-pipeline.md`, `design/agent-detection-efficient-engineering.md`, `design/corpus-building-efficient-engineering.md` §14, `docs/superpowers/specs/2026-10-17-fast-zero-loss-detection-design.md`, `docs/superpowers/plans/2026-10-17-run93-live-evidence.md`, `docs/superpowers/plans/2026-10-17-detect-fast-transport.md`, `docs/findings/2026-10-18-run99-detection-analysis.md`, `docs/findings/2026-10-19-run101-detection-analysis.md`.

---

## 8.1 Why git at all: the route decision

On 2026-10-15 three routes were costed against the 17,757-repo corpus (`design/detection-options.md`):

| | GitHub API | HTML scraping | Plain git |
|---|---|---|---|
| Work | ~53k REST + ~53k GraphQL calls | ~1–2 million page loads | ~35,500 git commands |
| Wall time | ~13 h minimum, budget-bound (1 token) | 1–2 weeks at a non-blocking pace | ~1 h (spec estimate) |
| Rules | sanctioned; secondary limits | `robots.txt` disallows `/*/*/commits/`, `/*/tree/`, `/*/comments`; AUP bans excessive bulk activity | sanctioned; no hourly quota; no token needed for public repos |
| Can't get | nothing — but not in time | nothing — slowly, against the rules | labels, comment threads, squash-merged branch names |
| Verdict | default, small corpora | **no** | second method, large corpora |

The decisive measurement was detection #3's API run (19 minutes to burn the hourly GraphQL budget, then 36 minutes stalled; [07 §7.10](07-api-detection.md)). Its 41,189 evidence rows over 882 repos became ground truth: re-cloning every repo its PR/branch evidence touched and replaying the checks recovered **40,618 rows (98.6%)** and **878 / 882 repos (99.5%)**; all 1,938 PR commits (40% from a plain clone, 86% after one PR-refs fetch, 100% after a targeted follow-up); but only **174 / 744 branch names (23%)** — 28% in merge-commit projects, 0% in squash/rebase projects, because the name does not survive in history. Per channel: commit_trailer 22,049/22,049, file 8,150/8,150, bot 7,390/7,390, author 793/793, pr_metadata 2,062/2,062, branch 174/744, issue 0/1, label 0/0.

Two later events changed the balance: the four-account pool made API runs fit in ~6 h ([07 §7.3](07-api-detection.md)), and v2 packs added participant rules that make `label`/`issue` matter (run #166: 3,316 label and 1,362 issue rows). Hence **hybrid**.

## 8.2 What each method can see

`LOCAL_CHANNELS = (file, author, branch, hidden_ref, bot, commit_trailer, pr_metadata)`; `API_ONLY_CHANNELS = (label, issue)`; the hybrid sidecar serves `SIDECAR_CHANNELS = {branch, label, pr_metadata}`. Channels a run selects but its method can't serve are recorded in `result_summary.skipped_channels` and as a warning "local scan skipped API-only channels: …". `issue` stays API-only even in hybrid: "it added 1 repo in 9,510 against run 101, and would cost a second query per repository" (`pr_sidecar.py`).

| Channel | API | Git | Hybrid |
|---|---|---|---|
| `file` | tree + `.gitignore` + content via Contents API (fast mode: targeted only) | `git ls-tree -r HEAD` + blobs through the walk session; **all** content candidates (no fast mode — reads are local) | git |
| `author`/`commit_trailer`/`bot` | GraphQL `history(first: N)` on HEAD | in-process walk of HEAD, depth = clone depth | git |
| `pr_metadata` | PR author/body/review/comment rules + PR→commit propagation (commit author == PR author) | commits reachable from each PR tip (newest N PRs, depth-limited) whose own identity/trailer matches → `propagated` hits | git **+** PR bodies/authors from GraphQL |
| `branch` | PR `headRefName` | merge messages ("Merge pull request #N from owner/branch", "Merge branch 'x'") + live remote `refs/heads/*` | git **+** API head refs (squash-merged names come back) |
| `label` | PR labels | skipped | GraphQL |
| `issue` | issues + PR participants | skipped | skipped |
| `hidden_ref` | `matching-refs` REST | `git ls-remote origin <namespace>/*`, fetch tips into `refs/gitcorpus/hidden/N`, read identities | git |
| history `total_commits` | GraphQL `totalCount` (live) | `None` (a depth-100 clone can't know) → falls back to frozen `run_items.commit_count` | git |

Semantics difference worth stating: git-mode `pr_metadata` is a **derived** channel. Run #99's analysis calls it "per-(commit, PR) propagation of commit matches" — 2,624,323 rows, 69% of that run's evidence. In the current code every commit reachable within `depth` of any of the newest `windows.prs` PR tips is attributed to the lowest-numbered PR that reaches it (`sha_to_pr.setdefault`), and each such commit whose identity or trailer matches yields a propagated row per matching rule. Because 100-deep walks from up to 100 tips cover far more than the 100-commit history window — base-branch history included — the channel dominates row counts. API-mode `pr_metadata` (run #166: 249,985 rows) is PR-level evidence plus author-equal propagation. **Row counts across methods are not comparable; repo-level presence is.**

## 8.3 One repository, end to end (`_scan_one`)

```
clone_lean(--single-branch --no-checkout --no-tags --depth=N --filter=blob:none)
   └─ retry_call(attempts=4, base 1 s ×2^(k-1) ×(1+jitter), skip if "dead")
   └─ marker .gitcorpus-clone-done (a kept clone with the marker is reused)
open RepoWalkSession (one `git cat-file --batch` child per repo, lazily)
file     → detect_files_local      (ls-tree; blobs via session; .gitignore)
history  → detect_history_local    (walk HEAD `limit=depth` in-process; fallback git log)
PR       → detect_pr_commits_local (ls-refs → fetch PR tips → walk tips → match commits)
branch   → detect_branch_local     (merge messages + remote heads)
hidden   → detect_hidden_refs_local
dedupe → _RepoScan → _repo_document (the same function the API path uses)
finally: phase metrics line, close session, release a reserved fleet permit
```

Three PR #6 changes apply to git and hybrid runs exactly as to API runs: `.gitignore` text goes through `detect/gitignore.gitignore_evidence` (every line the old reader counted keeps counting; parser-only finds are held out, D-18); multi-path file evidence no longer crashes the probe list (`local_channels.py` reads `evidence.get("path")`, D-1); and the document's `snapshot.head_oid` records the commit the walk started from (D-20; git mode records no tree SHA). Because `_repo_document` is shared, a git run's documents and summary carry the coding-agent headline and its two bounds ([07 §7.7–7.8](07-api-detection.md)); runs #99 and #101 predate it and store the broad list.

**`clone_lean`** (`gitio.py:441`): `git clone --quiet --single-branch --no-checkout --no-tags --depth=<depth> --filter=blob:none https://github.com/<o>/<r>.git <abs dest>`, run with `cwd = dest.parent` and an absolute dest ("git resolves the destination relative to the working directory it is started in"). Measured on a 30-repo stratified sample: 0.07–5.4 MB per repo (a 1.4 GB repo cloned to 0.9 MB), 1–4 s each; ~4 GiB projected if all kept, < 1 GB peak with scan-and-delete; full clones of the corpus would be ~693 GiB (median 5.8 MB; the 1,000 largest hold 63% of bytes; largest 24 GB). The clone estimator uses `CloneMode.DETECT` factor **0.006 × stored `size_kb`** (`enrich/cloner.py:43`).

**`git_env()`** (`gitio.py:90`) — every git child gets:

| Variable | Why |
|---|---|
| `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS=""`, `SSH_ASKPASS=""` | a dead/private repo must fail fast with "could not read Username", never pop a Windows credential dialog that blocks a worker for its 30-min timeout (a run-93 failure mode) |
| `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=<devnull>` | the operator's global config (proxies, `insteadOf`, hooks) must not change scan behaviour |
| `GIT_OPTIONAL_LOCKS=0` | optional locks are pure overhead with thousands of short-lived repos |
| `GIT_CONFIG_KEY_0=gc.auto 0`, `GIT_CONFIG_KEY_1=maintenance.auto false` | auto-gc/repack after fetches "would storm the disk" |
| `GIT_CONFIG_KEY_2=http.https://github.com/.extraHeader` = `Authorization: Basic base64(x-access-token:<token>)` (if a token is configured) | authenticated HTTPS lifts GitHub's per-IP anonymous clone throttling; scoped to `github.com` so the token never rides to another host; passed via `GIT_CONFIG_*`, **never argv**, and `_scrub_secrets` removes the token and its base64 form from every `GitError` message |

**`git_binary()`**: resolves once per process; on Git for Windows, `shutil.which("git")` returns the `cmd\git.exe` shim that spawns the real `mingw64\bin\git.exe` as a child — running the sibling directly "halves the per-invocation spawn cost". `GITCORPUS_GIT_BIN` overrides.

**`_run_git_process`**: `Popen` with stdin `DEVNULL` unless a file is supplied, polling `communicate(timeout=0.1)` so `cancellation.check()` runs every 100 ms; on deadline, kill and raise `TimeoutExpired`; on any exception the child is killed and reaped (`_terminate`). Long inputs (refspecs, paths, oids) always go through a temp file on stdin — "No argv-length assumptions" (Windows' command-line limit).

## 8.4 The PR channel: the expensive part

```
1. ls-refs    POST https://github.com/<o>/<r>.git/git-upload-pack   (protocol v2, keep-alive httpx)
              body: command=ls-refs, peel, ref-prefix refs/pull/, ref-prefix refs/heads/
              → {pr_number: sha}, {refs/heads/x: sha}; 401/404 → dead; other errors → `git ls-remote`
2. window     newest_pr_refs(refs, windows.prs)   (highest PR numbers = newest; same "last N PRs" as API)
3. fetch      git [-c fetch.negotiationAlgorithm=noop] fetch --quiet --depth <d> --filter=tree:0
                  --no-tags --no-write-fetch-head --recurse-submodules=no origin --stdin
              stdin: "refs/pull/N/head\n" × ≤2,000 per chunk; env GIT_NO_LAZY_FETCH=1; 600 s per chunk
4. snapshot   .git/.gitcorpus-pr-refs.json {version:1, refs}   (resume aid; deleted if listing is empty)
5. walk       walk_windows_with_records(repo, refs, depth)      (8.5)
6. match      every walked commit: identity + trailer matchers (forge="local"); v2 keeps only
              authorship/generated_code-eligible hits → pr_metadata {pr, commit, propagated: true}
```

The design history of steps 1–3 is the single most instructive episode in the project:

1. **Repair storm (run #93 / detect #21, 2026-10-17).** The original fetch wrote refs with `--filter=tree:0`. On a promisor remote, writing those refs made git discover missing objects and repair each with a separate hidden fetch carrying a full commit+tree closure — ~290 trees per repair pack with **93% overlap** iteration to iteration. Measured 2 h in: **6,183 packs / 677.7 MB** across the fleet; repos at 510 and 518 packs; a 3-PR repo with 130 packs; 10–40 minutes per repo; a scratch repro (`rust-stdx/stdx`, 44 PRs) never completed in 15 min. Run #93 was cancelled at 8,562 / 17,757 after ~10.4 h (12.6 repos/min average).
2. **First fix: `blob:none`.** Same repo: 10.1 s / 4 packs / 44 of 44 refs; a 592-PR repo 40 s / 8 packs. Lesson recorded as a canon rule: "on a promisor remote, 'which objects the fetch omits' is a correctness-and-liveness property of `git fetch` itself."
3. **Final transport ("detect fast transport", same day): back to `tree:0`, but safely.** Destination-less refspecs over `--stdin` write no ref files (nothing to "repair"), `--no-write-fetch-head` leaves no FETCH_HEAD, and `GIT_NO_LAZY_FETCH=1` — **scoped to this one command, never global** — forbids promisor round trips. That restored the smallest possible pack (commits only) without the storm. `tree:0` stays safe only because no later command resolves a tree: commit records are parsed inside the walker from raw `cat-file` objects.
4. **The hidden tax: `git show -s`** (`design/agent-detection-efficient-engineering.md` §5). Reading PR commits with `git show -s --format=...` resolves each commit's tree before honouring `-s`; with a `tree:0` fetch that is one lazy network round trip per commit — **392 lazy-fetch packs**, 317–370 s for `zeta-lang/zeta` (a 0.2 MB repo with 452 PR commits). Switching to `git log --no-walk` (and later to in-walker parsing): **3.4 s, byte-identical hits** (~100×). Rule: "on a filtered clone, any command that resolves a tree is a network command, however local it looks."
5. **Negotiation desyncs.** GitHub occasionally answers a have/ack round with something other than the expected section ("expected 'acknowledgments'", "protocol error"). `is_negotiation_failure` detects it; the chunk is retried with `-c fetch.negotiationAlgorithm=noop` ("sends done up front, so no acknowledgments section is expected"), and every later chunk of that repo skips negotiation outright — at the cost of re-receiving a few held commits.
6. **The ls-refs pre-probe** replaced `git ls-remote` with one HTTP POST over a per-thread keep-alive `httpx.Client` (user agent `git/2.47.1`, 30 s timeout, Basic auth with the first token). It also lets the scheduler decide admission *before* cloning (8.6).

Failure handling inside the channel: a fetch failure after retries falls back to the persisted ref snapshot ("A snapshot is a resume path only: after a failed fresh fetch it keeps the channel alive, but a successful fetch always wins") or returns `partial`; per-tip walk failures are collected (`on_failure`) so one bad tip does not lose the channel (status `partial`, note "N PR walk(s) failed (e.g. #n: …)"); a failed commit read returns `partial` — fixing the run-93 bug where `read_commits` silently returned `{}` and the channel said `ok` with no evidence.

## 8.5 `repo_walk`: `git rev-list` reimplemented in one pipe

**Problem.** One `git rev-list -n 100 <tip>` per PR ref: 0.31–0.53 s each (spawn-dominated), ~95% of a measured **26 git spawns/second** ceiling on this Windows machine, against corpus-head repos with 4,998–8,010 PR refs.

**Solution** (`RepoWalkSession`, `_walk_one`): one long-lived `git cat-file --batch` child per repository, shared by every channel (tree blobs, history window, PR walks) along with one parsed-commit cache. The walk replicates rev-list's default order exactly:

- a max-heap on committer timestamp (`(-ts, seq, oid)`), popping newest first; ties keep insertion order (`seq`), mirroring git's `commit_list_insert_by_date`;
- parents read lazily when their child is popped, in listed order, de-duplicated by a seen-set;
- `.git/shallow` entries are grafts (treated as parentless); a parent the promisor clone never fetched is treated as a shallow boundary ("exactly like a graft: stop expanding here");
- stop after `depth` pops.

**Exactness tiers** (fast-zero-loss design C2): (1) a tip whose reachable set is exhausted before `depth` is **set-exact regardless of order** — and attribution only consumes per-PR *sets* (PRs iterated sorted, `setdefault`, JSON-keyed dedupe); (2) order-dependent tips use the replicated order; (3) anomalies (missing or non-commit object, malformed ident, replace refs or alternates present) fall back to a real `git rev-list -n <depth>` spawn with `GIT_NO_LAZY_FETCH=1`. Optional self-healing verification: `GITCORPUS_WALK_VERIFY_PCT` (default 0; gates use 100) re-runs a sampled share of *order-dependent* windows through `rev-list`, at most `_VERIFY_MAX_PER_REPO = 2` spawns per repo, substitutes the true answer on mismatch, and after `_MAX_MISMATCHES = 3` disables the in-process path for the process; `verification_summary()` lands in `field_stats.walk`.

**Watchdog.** "A lazy fetch can stall behind a network round trip forever": each batch operation is bounded by `GITCORPUS_CATFILE_OP_TIMEOUT_SECONDS` (60) and the whole repository walk by `GITCORPUS_CATFILE_REPO_TIMEOUT_SECONDS` (180).

**Measured.** PerryTS/perry's **8,010 tips walked in 57.3 s** in one process (the old pipeline spent ≈8 min on spawns alone); the walk-equivalence gate (`scripts/verify_walk_equivalence.py`) checked **4,689 tips across 52 repos against `git rev-list -n 100` with 0 mismatches**; baseline before the fast-transport phase: stdx 44 tips / xybrid 592 / perry 8,014, 544 checks, 0 mismatches.

Blob reads use the same idea (`_read_blobs_batch`): one `cat-file --batch` for every `HEAD:<path>` requested (with `GIT_NO_LAZY_FETCH=1`), degrading to per-path `git show` on any parse error. Without a session, needed blob oids are fetched in **one** promisor batch first (`fetch_blobs`: `git -c fetch.negotiationAlgorithm=noop fetch origin --no-tags --no-write-fetch-head --recurse-submodules=no --filter=blob:none --stdin`) — GitHub refuses "fetch this blob by id" directly ("did not send all necessary objects") but serves the promisor's batched object fetch; `.gitignore` + up to five probes went from up to six lazy fetches (1–3.3 s each) to one round trip.

## 8.6 The fleet: processes, threads, admission, gate, breaker

`run_git_detection` (`git_orchestrator.py:946`) chooses between a thread pool and a **multi-process fleet**. The fleet is used when `cfg.processes > 1`, no test doubles are injected, and `os.name == "nt"`. The serve layer passes `processes=4` and `workers=settings.detect_concurrency` (64 under the corpus preset).

```
parent (executor thread)
 ├─ contain_process_tree()                (job object: kill-on-close for the whole tree)
 ├─ mp "spawn" context; Queue; Event(cancel)
 ├─ breaker Values ×3 (shared doubles); BoundedSemaphore(pr_gate_permits = GITCORPUS_PR_GATE or 32)
 ├─ slices = candidates[i::4]             (round-robin, so each process gets a popularity mix)
 └─ 4 × Process(_scan_worker_main, threads = workers // processes = 16)
        each: ThreadPool(16) → _scan_one …; results → out_queue ("scan", scan, failure)
parent: drain queue → _settle_scan (finalize/merge, retain, persist ×3 attempts) →
        background deletion pool (2 threads) removes each clone → progress.report
```

Why processes: matching, JSON and pkt-line parsing are CPU work that contends on one GIL across 64 threads; "spread scan work over processes and cut per-repo overhead" (commit `16600a9`, 2026-10-17) was part of the run-93 rebuild. The code enables the fleet only when `os.name == "nt"` — the pipeline was tuned on the Windows development machine (job-object containment, `taskkill /T`, the measured spawn ceiling); other platforms take the thread-pool path, which shares every other mechanism (breaker via plain local values, retry wave, low-disk stop, deletion pool).

**Two-lane admission** (`_admit`): each candidate is pre-probed with ls-refs (`remote_refs_for`), and its PR set is capped to the newest `windows.prs` *before* classification "so a repo whose newest PRs fit under the monster threshold never reserves a fleet permit".
- A probe raising a **dead** `GitError` → a `_failed_scan` is emitted immediately, **without cloning**.
- A **monster** (> `_MONSTER_PR_THRESHOLD = 500` PR refs in window) needs a fleet permit. If `_acquire_gate(blocking=False)` succeeds, it is admitted with the permit reserved (released in `_scan_one`'s `finally` — legal because a `BoundedSemaphore` has no thread ownership). If not, the monster is requeued at the head *with its probed refs* (never re-probed) and the candidate from the **tail** is admitted instead — "so a wave of giants cannot starve the ordinary lane". A monster left alone in the queue is admitted anyway and its fetch blocks on the gate per chunk.
- Any other probe surprise just submits the repo unprobed — "The probe is an optimisation".

Monster fetches take the gate **one chunk at a time, never across the whole repo**, polling every 0.5 s so cancellation is noticed.

**Before every admission**: `breaker.wait_if_open()` and a disk check — `free_disk_mb(scan_root) < LOW_DISK_THRESHOLD_MB (2,048)` stops scheduling with a `low_disk` message ("stopped scheduling after X of Y repos"); the run ends partial, already-scanned repos kept.

**Failure taxonomy** (`classify_git_failure`, stderr phrase tables):

| Class | Signals | Policy |
|---|---|---|
| `dead` | "not found", "could not read username", "authentication failed", "returned error: 404/401" | no retries; `unavailable`, `failure_class: dead` |
| `transient` | DNS/connect/reset/timeouts, "early eof", "rpc failed", HTTP 403 ("anonymous clones: rate limiting, not privacy"), 429, 5xx, "rate limit", "abuse detection", "remote end hung up", negotiation desyncs, `TimeoutExpired` | breaker `record_failure`; deferred to the **second wave** (one fresh attempt after the slice drains; clone kept for it) |
| `local` | `index.lock`, "cannot lock", "unable to create", "already exists and is not an empty directory", "permission denied", "no space left" | inline retry via `retry_call` |
| `fatal` | anything else | fail fast, record note |

**Circuit breaker** (`detect/breaker.py`): shared `multiprocessing.Value`s so all four processes see one state; `time.monotonic` is machine-wide on supported platforms. 5 consecutive transient failures → pause everyone for `min(30 × 2^(trips−1), 600)` s; any success resets. Run #93's DNS outage had "silently consumed **3,717 repositories — 21% of the corpus**"; with the breaker and retry wave, "an outage is a scheduled pause, not a data loss" — runs #99 and #101 ended with **0 transient** failures (54 and 58 dead).

**Cancellation**: workers poll the shared `Event`; the parent, on `RunCancelled`, sets it, joins for up to 10 s, then `_kill_tree` — `taskkill /F /T /PID` on Windows, because `terminate()` signals only the worker and its `cat-file --batch` children "keep running until the app-exit job object closes, leaking handles and a slot of bandwidth per dead worker". On a stop the clone sweep is skipped "so the status flips immediately"; leftovers are reclaimed by the console's **Flush** action (`POST /detections/flush` deletes `clones/detect-<id>` folders not used by an active run) or by the resume.

**Deletion**: `_remove_tree` retries five times (0, 0.2, 1.0, 0, 0.5 s) with an `onexc` handler that clears the read-only bit — "Git for Windows marks pack files read-only; without clearing the attribute rmtree's unlink fails and the whole sweep survives". Clone root: `GITCORPUS_CLONES_ROOT`, recommended off OneDrive (e.g. `D:\gitcrawl-clones`) "so OneDrive/backup watchers do not churn the git objects" — OneDrive Known Folder Move over `clones/`, Defender scanning and IDE indexers are listed among run #93's environmental problems in the fast-zero-loss design.

## 8.7 Settling a scan: persistence, checkpoints, resume

`_settle_scan` "never lets one repo sink the run": the hybrid merge (`finalize`) failing keeps the plain git scan (`enrichment skipped` warning); a retain failure becomes a `fatal` failed scan; persistence is attempted **3 times** (0.5 s, 1.0 s backoff) and a final failure is a run warning while the scan still rides the payload ("the executor snapshots every payload item, so a single bad repository costs at most its own evidence rows").

`_persist_scan` writes evidence, facets, the run item **and the checkpoint in one transaction** — "a resume never sees a checkpoint whose evidence is missing, or the reverse". `clean = no finalize error ∧ no partial/unavailable channel ∧ not unavailable ∧ document.pr_api in (absent, "ok")`.

On resume, `_load_finished` loads clean checkpoints joined to their run items; a checkpoint whose `contribution` no longer parses as the current `_SummaryContribution` (summary fields changed since it was written) is **deleted with its evidence, facets and run item** so the repo is rescanned "rather than double-counted". Finished repos are folded into the summary from their stored contributions; progress starts at `resumed / resumed + total`.

## 8.8 Hybrid: the PR-metadata sidecar (`detect/pr_sidecar.py`)

"A local clone sees every commit but nothing GitHub stores outside git: PR descriptions ('Generated with Claude Code'), PR authors, head branch names of squash-merged PRs, labels, and PR creation dates."

- Runs in the **parent** process beside the clone fleet. `prefetch(full_names)` primes a lookahead window of `_DEFAULT_LOOKAHEAD = 256` futures in candidate order; `result(name)` pops (or fetches on demand) and tops the window back up — at most 256 results held.
- One query per repo: `_PR_METADATA_QUERY` — `pullRequests(first: windows.prs, orderBy CREATED_AT DESC) { number createdAt headRefName bodyText author{login} labels(first:20) }` — no commits, comments or reviews, "so a 100-PR window stays about one GraphQL point". Each token covers ~5,000 repos/hour.
- Identities rotate round-robin over every configured token (at most 4) under a lock; workers = `min(12, 3 × tokens)`; audit phase `detect:pr-metadata`.
- **Breaker**: 25 consecutive *retryable* `partial` results (`_DEFAULT_FAILURE_LIMIT`) trip it; every later fetch returns `skipped` with "PR metadata API disabled after N consecutive failures (last: …); git evidence unaffected", a run warning, and the run is partial. Permanent per-repo answers reset the streak ("a permanent per-repo answer says nothing about the API").
- **Merge** (`merge_pr_metadata`): never downgrades a git channel. `label` becomes a real channel carrying the API status; API `branch`/`pr_metadata` hits join the git results; PR `created_at` attaches to the PR result so `first_signal_at` can date PR evidence the clone found undated; the API status is recorded separately as `document.pr_api` (and a note when not ok). A repo whose clone failed has no git evidence to enrich; its prefetched result is discarded.

## 8.9 Diagnostics: phase metrics

With `GITCORPUS_PHASE_METRICS=<dir>`, every scheduled repo appends one JSON line: `probe_ms, clone_ms, files_ms, history_ms, pr_listing_ms, pr_fetch_ms, walk_ms, total_ms, refs_count, gated, gate_wait_ms, cat_file_spawns` (dead repos get a line with only `probe_ms`). Collected through a contextvar so deep code (`fetch_pr_refs`) can stamp timings without plumbing. Diagnostics only — never read by the pipeline.

## 8.10 The git runs on corpus #87, in numbers

| | Run #93 (detect #21) | Run #99 (detect #27) | Run #101 (detect #28) |
|---|---|---|---|
| Pack | `2026-10-14` | `2026-10-14` | `2026-10-19` |
| Outcome | cancelled 8,562 / 17,757 after ~10.4 h | partial (54 dead) | partial (58 dead + 4 partial channels) |
| Duration | — | 7 h 14 m (≈41 repos/min) | 5 h 26 m (scan 5 h 01 m; 54.5/min avg, ≈76/min peak window) |
| Evidence rows | 1.2 M (preserved as baseline) | 3,816,399 | 3,036,007 at the time; 3,036,019 today |
| Repos with signal | — | 14,779 (83.2%) | 13,837 at the time; 13,064 today |
| Commit ratio | — | 20.09% | 18.59% |
| Earliest first signal | — | 2016-07-26 (false positive + imported history) | 2022-06-19 |

Run #101's two "today" numbers come from a deliberate backfill on 2026-11-11, when `Generic` was demoted from pseudo-agent to shared marker (`docs/analysis-diagnostics-progress.md`): 6,606 documents were re-projected, 773 repos became marker-only, and 12 received a v1 content fallback (7 Codex, 5 Claude Code) — the 12 `content` rows.

Run #99 → #101 deliberately changed semantics in three places (trailer scope: generic `Token:` lines only after the last blank line and only with distinctive patterns; identity corroboration for ambiguous names; ratio 0 → `none` instead of `experimental`) after run #99 quantified a false-positive mechanism. The throughput gain came from fixing the run-99 "6–8 minute all-walkers stall" (all 64 walkers in the deep phase at once) and gate pathologies. Run #101's PR-metadata channel is still the largest by rows (2,391,637) — the derived propagation described in 8.2.

**Replay and equivalence gates.** `scripts/verify_detection_replay.py` re-scans repos covered by a preserved run and asserts byte-identical `detection_evidence` rows and `run_items.detection` documents modulo timestamps; divergences must be *proven* drift (commit dates, `pushed_at`) or recovery. The fast-zero-loss rollout used 120 sampled / 67 compared repos with **0 regressions** and 8 proven drift-or-recovery divergences — one repo came back with 14 agents where run #93 had found 3, because #93 had recorded its PR channel as damaged.

## 8.11 The git estimate on the options page

`/partials/detections/{run_id}/estimate` shows both methods side by side for the selected top-N: API (via `estimate()`, [07 §7.9](07-api-detection.md)) and git: `estimated_mb = Σ 0.006 × size_kb`, free disk, `hours_low = repos × 4 s / min(workers, 32) / 3600`, `hours_high = repos × 12 s / min(workers, 32) / 3600`, plus low-disk warnings (fast-zero-loss design C7, "Estimator honesty": the original 1–4 s/repo clone-only model was replaced because "PR-heavy corpora skew high"). For a v2 pack in full mode the API side also prices the fast-mode alternative.
