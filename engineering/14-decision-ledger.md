# 14 — The decision ledger

[← index](README.md) · [← 13 Run #166 walkthrough](13-run-166-walkthrough.md) · [15 Known defects →](15-known-defects.md)

Every significant engineering decision in one place: what was chosen, what was rejected, why, and what evidence or incident forced it. Each row links to the file that explains the mechanism; the row itself carries only the decision. Ruling ids (R1–R58, P1–P16) are from `docs/development-log.md`; failure ids (F-1…F-16) and hypothesis ids (H-…) from `design/methodology.md` Part IV.

---

## 14.1 Product and scope

| Decision | Rejected alternative | Why / evidence | Where |
|---|---|---|---|
| **Live-only**: a run measures GitHub at `ran_at`; no pollers, caches, watermarks, tails (D4) | continuously crawled catalogue (SEART-style), background refresh | defensibility: every row traceable to one measurement; nothing to keep alive; repeat-run freshness parked as a product decision | [00 §0.2](00-orientation.md) |
| Freeze results as bundles + `run_items`, keyed by `filter_hash` | re-query on demand | replay, diff and citation need the frozen layer; re-running drifts (`total_count` 38,820 → 38,833 in 5 h) | [01 §1.3](01-runtime-substrate.md), [03 §3.8](03-find-pipeline.md) |
| Corpus = a *name* for a finished run, never copied | snapshot tables per corpus | deleting a corpus cannot orphan detection history | [05 §5.5](05-corpora-and-imports.md) |
| Detection scans frozen `run_items` only; never searches | detection with its own discovery | separation of measurement and analysis; same corpus can be scanned by several methods and packs | [07 §7.4](07-api-detection.md) |
| Scraping ruled out | HTML crawl | `robots.txt` disallows the needed pages; AUP; 1–2 M page loads | [08 §8.1](08-git-hybrid-detection.md) |
| Honest incompleteness: any warning → `partial` | best-effort "done" | product principle 2; every truncation is enumerated | [03 §3.8](03-find-pipeline.md) |
| `min_loc`/`max_loc` recorded but flagged unenforceable (R44) | silently ignore, or clone to count | LOC needs a clone; `loc-dilemma.md` designs a six-tier estimator, not built | [03 §3.3](03-find-pipeline.md) |
| Single operator, localhost, no auth; TrustedHost + Origin + double-submit CSRF | multi-user auth | scope: a research instrument; do not expose without real auth | [11 §11.3](11-console.md) |

## 14.2 Runtime and storage

| Decision | Rejected | Why / evidence | Where |
|---|---|---|---|
| One in-process executor thread (R30); priority 0 API calls, 1 runs | Redis/Celery queue, parallel runs | simplicity; one run at a time cannot contend for one token's budget; cost: a 5 h detection blocks everything | [01 §1.3](01-runtime-substrate.md) |
| Orphan recovery at startup (`failed: orphaned`) + resume | silent zombie runs | F-4 (runs 5–7); #164/#165 on the day of #166 | [01 §1.1](01-runtime-substrate.md) |
| Windows job object (kill-on-close) for the whole process tree | rely on child cleanup | orphaned `git cat-file` workers holding clone locks | [01 §1.1](01-runtime-substrate.md), [08 §8.6](08-git-hybrid-detection.md) |
| Separate engine/pool for background runs | one shared pool | page traffic must not starve a scan's writes and vice versa | [01 §1.2](01-runtime-substrate.md) |
| `SET LOCAL statement_timeout = 15 s` for page reads; 503 on timeout | unbounded page queries | polling tabs piled up slow queries until the pool died | [01 §1.5](01-runtime-substrate.md) |
| Immutable GitHub `id` as primary key; `full_name` mutable `citext UNIQUE` with history; tombstones | name as key | renames/transfers fork data; name-collision repair renames the holder `name~id` | [03 §3.6](03-find-pipeline.md) |
| `run_items.repo_id ON DELETE SET NULL` (R55) | cascade | deleting a repo must not erase history | [01 §1.6](01-runtime-substrate.md) |
| Freeze `repo_created_at`/`commit_count` into `run_items` (0020) | read mutable `repos` at analysis time | analysis must not change when the mirror is refreshed | [01 §1.6](01-runtime-substrate.md) |
| Settings: env → DB row → default, env-pinned read-only; corpus preset leaves token mode alone | config file | operator edits without restarts; an env pin is authoritative; pool4 is an attestation, not a speed knob | [01 §1.8](01-runtime-substrate.md) |
| Dead code is deleted, quarantined surfaces enumerated (R58 supersedes R24/R57) | keep unwired code "for later" | "dead code is a trap; deleted work is recoverable from git" | [03 §3.10](03-find-pipeline.md), [12 §12.3](12-quality-gates.md) |
| Migration 0027 builds indexes `CONCURRENTLY` | blocking builds (0005–0007, 0020, 0022, 0025) | detections must keep writing during upgrades | [01 §1.7](01-runtime-substrate.md) |
| Owner upserts serialised by a transaction-level advisory lock (2026-12-05) | retry on `IntegrityError`; leave the read-then-write race | parallel discovery shards collided on a new owner's login and ended the run (CI run 47549712215); a lock is deterministic and cheap next to API-bound discovery; a retry would double-count batch stats | [03 §3.6](03-find-pipeline.md), [15](15-known-defects.md) R-3 |

## 14.3 Talking to GitHub

| Decision | Rejected | Why / evidence | Where |
|---|---|---|---|
| Validate every qualifier before any call; typo hints | trust GitHub | silent `200` on typos; the delta test proves filtering narrows | [03 §3.2](03-find-pipeline.md) |
| GraphQL discovery (batched counts ≤ 20 windows/query, pages of 100) | REST search (30/min) | 20 min → 68 s; ~430–500 points for 39k ids | [03 §3.4](03-find-pipeline.md) |
| **Replace** the `created:` token when sharding | append | GitHub unions duplicate qualifiers; F-3 (run 7 burned 8 h 14 m) | [03 §3.4](03-find-pipeline.md) |
| Oversized single-day windows fetched and flagged | drop them | honesty; never silently lose a window | [03 §3.4](03-find-pipeline.md) |
| Batched GraphQL hydration (29 aliases = 1 point) with per-repo REST fallback; requeued chunks split in half | REST per repo | ~29× cheaper; one bad repo never poisons neighbours | [02 §2.7](02-github-transport.md) |
| Persist `BatchStats` (values vs fallbacks vs handled) per run | trust the happy path | F-2: `owner.databaseId` made every batch fall back silently for 5 days | [02 §2.7](02-github-transport.md) |
| Limiter: Redis Lua fixed window + concurrency slots, reconciled to headers, anchored to `x-ratelimit-reset`, stale-window headers ignored | client-side counting only | one in-flight-across-reset header once "parked every worker for ~55 minutes per hour" | [02 §2.4](02-github-transport.md) |
| `bound_concurrency` for discovery's 32 workers | one global slot cap | F-5: 176/192 shards dead at 10 slots | [02 §2.7](02-github-transport.md) |
| Pool-wide pause + 60→480 s escalation + jitter + 15-hit budget on 403/429 | per-worker sleep | runs 24–28: 159/19/68/83 × 403 in synchronised waves | [02 §2.10](02-github-transport.md) |
| Settled single-token operating point: batch 20, concurrency 17–20, adaptive off (stored settings; the code default batch stays 29) | audit's batch 29 / C 32–40 projection; adaptive default-on | H-10, H-11, H-12 falsified by production; runs 29/30 zero 403s | [02 §2.8, §2.10](02-github-transport.md) |
| Credentials only to `https://api.github.com`; redirects re-checked; `trust_env=False`; fingerprints only | default httpx behaviour | a redirect or Link header must never leak a token; the GitLab collector does not follow this rule yet ([15](15-known-defects.md) D-14) | [02 §2.2](02-github-transport.md) |
| Error text truncated before any upstream-body marker, 300 chars | store raw exceptions | GitHub bodies never reach the console | [01 §1.3](01-runtime-substrate.md) |

## 14.4 Enrichment and geo

| Decision | Rejected | Why / evidence | Where |
|---|---|---|---|
| Cost-ordered virtual filters (record → mirror → single → batched → deep), survivors only (D12) | fetch everything | a repo failing a cheap screen never spends calls | [03 §3.7](03-find-pipeline.md) |
| One tree call answers all path questions; truncated-and-absent = unknown | N contents calls; truncated = absent | cost; honesty | [03 §3.7](03-find-pipeline.md) |
| Conservative geo: agreement of independent signals or `unmatched`; versioned cache | first-match geocoding | "a false country is worse than an honest unknown" | [04 §4.2](04-geo-resolution.md) |
| Geo precision validated by blinded double annotation and holdout gates | accuracy inferred from unit tests | tests prove rules, not truth | [04 §4.5](04-geo-resolution.md) |
| Detection countries from stored signals only | fetch owners during detection | no extra API spend; never fails a detection | [04 §4.4](04-geo-resolution.md) |

## 14.5 Detection: rules

| Decision | Rejected | Why / evidence | Where |
|---|---|---|---|
| Packs are frozen, versioned, independent; fixes ship as new versions | edit in place | evidence rows must be reproducible against the exact rules that produced them; `2026-11-15` bugs → `2026-12-01` | [06 §6.1](06-trace-packs.md) |
| v1 = the papers' heuristics verbatim (+ `CONVENTIONS.md` exclusion) | own rule set only | comparability with Robbes et al.; replication via `2026-10-19` | [06 §6.2](06-trace-packs.md) |
| v2 lifecycle model: families, rule lifecycle, semantics, metric eligibility, rejection ledger | flat regex → agent | "ever observed" ≠ "currently configured" ≠ "authored commits"; review bots ≠ authorship | [06 §6.4–6.5](06-trace-packs.md) |
| "Detect broadly, count narrowly": adjacent/watch families stored but excluded from the coding-agent denominator | omit them / count them | visibility without inflation. Enforced in the headline since PR #6 (`Pack.headline_family_ids()`); before it, 26 run-#166 repos counted only through adjacent or watch families ([15](15-known-defects.md) D-16) | [06 §6.9](06-trace-packs.md), [07 §7.7](07-api-detection.md) |
| Ambiguous words match only exact logins or corroborated names | substring on names | humans named Claude; the `cursor` noun | [06 §6.3](06-trace-packs.md) |
| `Generic` (`AGENTS.md`) is a marker, never scored; content attribution only when exactly one agent is addressed, only as fallback | count `AGENTS.md` mentions | 100-file sample: bare mentions agree 12–98% | [06 §6.8](06-trace-packs.md), [07 §7.7](07-api-detection.md) |
| Only the final trailer block is parsed | regex anywhere in messages | prose tokens like `Herder-Session:` | [06 §6.6](06-trace-packs.md) |
| Release gate: rollup, one-status-per-path, retired-family consistency | review by eye | the three `2026-11-15` builder bugs | [06 §6.10](06-trace-packs.md) |
| ~~Rebuild run #166 from stored rows under `2026-12-01` instead of re-scanning~~ **Superseded 2026-12-05** by "label before the confirmatory re-run" (14.9): one re-run of every stack on the post-labelling pack | re-scan | a re-scan can't repeat the window; corrections never widen a match. The rebuild script was never written | [06 §6.10](06-trace-packs.md) |

## 14.6 Detection: methods and engineering

| Decision | Rejected | Why / evidence | Where |
|---|---|---|---|
| API remains the default method | git-only | small corpora finish fast; only API sees issues and PR comments/reviews | [07](07-api-detection.md) |
| Git as a second method (lean `blob:none` clones + PR refs) | API for large corpora | detection #3: budget gone in 19 min; replaying its evidence on clones recovered 878/882 repos (99.5%) and 98.6% of rows at zero quota | [08 §8.1](08-git-hybrid-detection.md) |
| Hybrid (git + one ~1-point GraphQL PR query per repo) | "why not a hybrid" (2026-10-15) | v2 participant rules made labels/PR bodies matter; squash-merged branch names come back | [08 §8.8](08-git-hybrid-detection.md) |
| Four-account pool, exactly 4 distinct accounts, 400-unit reserve, 2→3 per identity, pool-wide brake | share tokens / one account | legitimate 4× budget; run #166: 0 secondary hits | [07 §7.3](07-api-detection.md) |
| Identity-scoped 404 retry on another account | trust one 404 | "a repository one pooled account cannot see may be readable by another" | [07 §7.5](07-api-detection.md) |
| Fast mode skips broad content reads (API only) | always full | v2 full mode = 8.5 REST calls/repo (#165) vs 3.0; 8.2 h → 6.2 h estimate | [07 §7.6](07-api-detection.md) |
| `scan_mode` written to the spec only when `fast` | always write it | keeps every pre-fast-mode `filter_hash` and summary valid | [07 §7.1](07-api-detection.md) |
| Paged PR fallback 50/25/10 | single 100-PR query | 504s on heavy PR windows (35 in detection #3; 148 5xx in #166) | [07 §7.6](07-api-detection.md) |
| Per-repo transaction (evidence + facets + run item [+ checkpoint]); strip hits after commit | hold everything until the end | memory for 60k-repo corpora; resumable git runs | [07 §7.4](07-api-detection.md), [09 §9.1](09-detection-persistence-and-exports.md) |
| PR fetch: `tree:0` destination-less refspecs over stdin with `GIT_NO_LAZY_FETCH=1` | `tree:0` writing refs; `blob:none` | run #93's repair storm (6,183 packs); smallest pack without repairs | [08 §8.4](08-git-hybrid-detection.md) |
| Never resolve trees on a filtered clone (`git show` → `log --no-walk` → in-walker parsing) | `git show -s` | 392 lazy fetches, 317–370 s → 3.4 s, identical hits | [08 §8.4](08-git-hybrid-detection.md) |
| In-process rev-list in one `cat-file --batch` pipe; exactness tiers; verify-and-self-disable | one `rev-list` spawn per PR tip | 26 spawns/s ceiling; 8,010 tips in 57 s; 0 / 4,689 mismatches | [08 §8.5](08-git-hybrid-detection.md) |
| Failure taxonomy + fleet circuit breaker + retry wave | retry everything / record anonymous failures | run #93 DNS outage consumed 3,717 repos (21%) | [08 §8.6](08-git-hybrid-detection.md) |
| Two-lane admission with ls-refs pre-probe; monster permits per chunk | FIFO | run #99's 6–8 min fleet-wide stall with all 64 walkers in the deep phase at once; "a wave of giants cannot starve the ordinary lane" — run #101 had no such stall | [08 §8.6](08-git-hybrid-detection.md) |
| Askpass hardening and isolated git config | defaults | credential dialogs blocked workers for 30-min timeouts | [08 §8.3](08-git-hybrid-detection.md) |
| Checkpoints only for clean repos; stale contributions rescanned | checkpoint everything | a resume must never double-count or skip a partial repo | [08 §8.7](08-git-hybrid-detection.md) |

## 14.7 Persistence, exports, analysis

| Decision | Rejected | Why / evidence | Where |
|---|---|---|---|
| Server-side run-wide evidence filters with a facet table | in-page DOM filtering | run #99: filters only saw 25 rows; 5–15 s → 0.2–0.6 s | [09 §9.2–9.3](09-detection-persistence-and-exports.md) |
| Detect exports always regenerated from the DB, streamed in 1,000-row partitions; 409 while running | serve the bundle file | stale-by-schema bundles; a mid-run "complete-looking" 1M-row CSV | [09 §9.5](09-detection-persistence-and-exports.md) |
| One physical line per record, BOM, formula guard | raw CSV | Excel mojibake, multi-line snippets, CSV injection | [09 §9.5](09-detection-persistence-and-exports.md) |
| Identity in filenames, not per row | `run_id`/`pack_version` columns | 1 GB exports; redundancy | [09 §9.5](09-detection-persistence-and-exports.md) |
| Analysis from one versioned snapshot keyed to `finished_at`, built at completion, stampede-locked | compute per request | report and dashboard must agree; cold build 44 s for #166 | [10 §10.4](10-analysis.md) |
| Diagnostics with Wilson intervals, sensitivity envelopes, owner clusters, "bounded observation" language | headline percentages only | defensibility of every number | [10 §10.3](10-analysis.md) |
| Keep all repos; window commits (adoption window, cutoff 2025-01-01 for cohorts) | exclude pre-cutoff repos | the installed base is where adoption happens | [10 §10.2](10-analysis.md) |
| Record the code version (`{commit, dirty}`) in every bundle and detect summary, taken once at import (2026-12-05, R10) | trust the operator's notes | no stored run before PR #6 could say which code produced it | [01 §1.3](01-runtime-substrate.md) |
| Unknown values exported blank, never 0 (coverage, completeness, commit ratio) | write 0 / `false` | the cross-stack exporters wrote 0% coverage for all 11,293 Go repos; an unknown must never look like a measurement | [09 §9.5](09-detection-persistence-and-exports.md), [15](15-known-defects.md) X-1 |
| Every stored excerpt e-mail-redacted, with an address cut at the excerpt's edge widened first (2026-12-05) | redact only commit messages | instruction-file snippets were stored unredacted; truncation could leave `jdoe@examp` | [06 §6.8](06-trace-packs.md), [15](15-known-defects.md) D-21 |
| Rater sheets carry opaque IDs; the mapping lives in a separate key (2026-12-05) | show the sampler's item IDs | IDs named the stratum and the decoys, breaking blinding | [06 §6.11](06-trace-packs.md), [15](15-known-defects.md) L-8 |

## 14.8 Process

| Decision | Why | Where |
|---|---|---|
| Golden snapshots + OpenAPI hash pin; every new GET route gets coverage (P1) | no unintended UI/API drift | [12 §12.4](12-quality-gates.md) |
| Test DB must end in `_test`; CI proves a missing test DB fails | destructive fixtures can't hit real data; green CI can't be a skipped CI | [12 §12.2](12-quality-gates.md) |
| Differential gates (walk equivalence, detection replay) before shipping transport changes | "exactness is non-negotiable" | [12 §12.7](12-quality-gates.md) |
| Rulings recorded with "cost if wrong"; dated status banners on every plan | decisions stay auditable; stale plans are never mistaken for current behaviour | [12 §12.8](12-quality-gates.md) |

## 14.9 Measurement definitions and validation (2026-12-05)

Recorded from the dissecting-literature analysis (outside this repo). **Decided** rows are the user's rulings (all rows below are ruled; the two labelling rows were confirmed on 2026-12-05). The narrow headline, its two bounds and the labelling tool are implemented on branch `fix/measurement-and-labelling` ([PR #6](https://github.com/Thabettt/gitcorpus/pull/6), merged into `main` 2026-12-05 as `afd01f3`); [07 §7.7–7.8](07-api-detection.md) describes the new count. Stored runs, #166 included, keep the definition they were scanned under.

| Decision | Rejected | Why / evidence | Where |
|---|---|---|---|
| **Decided.** The headline is **coding-agent adoption**: a repo counts if a coding agent configured, worked on or wrote code in it. AI code review alone is reported on its own line ("AI code review only"), next to a broad "any AI agent in the workflow" line. The rule excludes the review *evidence*, not the family, so Codex review plus a Codex-authored commit still counts. Comparisons with other papers use the headline | (a) Keep counting review participation as adoption. (b) File review agents under the `bot` channel. (c) Drop review evidence entirely | The study is about coding agents. *Agentic Much?* and AIDev don't count PR reviewers, so the broad count isn't comparable. The `bot` channel is for noise (Dependabot, CI), while a review agent is a real AI tool someone chose to install, so (b) mislabels it and (c) loses it. Rust run #166: 12,974 (73.1%) → **12,704 (71.5%)** with D-16 and the `2026-12-01` family filing (12,730 under the original `2026-11-15` filing) | [15](15-known-defects.md) D-16, D-17 |
| **Decided (2026-12-05).** The headline is reported as **two bounds**. Upper: a coding agent is **configured now or was used** (`repos_with_signal`, 12,704 = 71.5% for Rust run #166). Lower: **evidence of use** (`repos_with_use_evidence`): commits, PRs, branches and other activity, authorship or generated-code evidence, not configuration, orchestration or review (10,033 = 56.5%). The gap is 1,598 repos with only a committed configuration file and 1,073 with only a `.gitignore` line. Labelling narrows the upper bound by measuring how often configuration matches are genuine | (a) Count configuration-only repos as adopters with no lower figure. (b) Drop configuration-only repos from the headline | A configuration file shows setup, not use, and 21% of the headline rests on configuration alone (committed files or `.gitignore` lines), so (a) can't be defended alone. But many agents (Cursor, Cline, Kiro, Trae, OpenCode and most smaller ones) leave no trace in git, so for them configuration is the only evidence: dropping it (b) would measure which agents sign their commits, mostly Claude Code's default co-author line, not adoption. Evidence of use undercounts too (squash merges, stripped trailers). Two bounds state both limits openly. "Current" means the matching rule isn't `legacy` or `retired`, not that the evidence is recent. The scan reads each repo's latest 100 commits and 100 PRs, so the lower bound is "evidence of use in that window" and misses older use. Orchestration and recovery-checkpoint evidence count toward the upper bound only | [07 §7.7–7.8](07-api-detection.md), [09 §9.5](09-detection-persistence-and-exports.md) (`use_evidence_present`) |
| **Decided (2026-12-05).** **Parsing `.gitignore` never changes what counts.** Every match the old line-as-path reader counted keeps counting, including `!x` lines (tagged `negation`) and wildcard lines. Matches only the parser finds are stored, held out of the headline, and labelled in their own small stratum (20 items, scored apart, never applied to rule classes) | (a) Count only what the parser understands (the first version: it silently lost 380 run #166 pairs and 3 headline repos). (b) Count parser-only finds straight away | (a) eliminates evidence and moves the headline without anyone deciding to. (b) counts spellings whose precision nobody has measured. Keeping old matches and holding new ones back means no evidence disappears, and every change to the count goes through labelling | [15](15-known-defects.md) D-18, L-7 |
| **Decided (2026-12-05, final).** **CodeRabbit's non-review evidence keeps counting.** Its `.coderabbit.yaml`, the PRs it opens and the commits it authors count toward the headline like any coding-agent family's evidence; only its review participation stays out, as for every review agent | Treat `coderabbit.config` as review evidence, which would drop 17 Rust repos (of 33 that count only through CodeRabbit: 17 config-only, 6 CodeRabbit-opened PRs, 10 CodeRabbit-authored commits) | The rule excludes review *evidence*, not the family, and stays as worded. The user's final call after seeing the split | 14.9 (headline row); [15](15-known-defects.md) D-17 |
| **Decided (2026-12-05).** **Label before the confirmatory re-run**: measure precision on stored hits, fix weak rules in a new pack, then re-run all stacks once on that pack | Re-run first on `2026-12-01`, then label | `2026-12-01` changes only filing (rollup, lifecycle). Every rule matches the same traces as `2026-11-15` apart from the OpenHands split ([06 §6.10](06-trace-packs.md)), so labels on stored hits measure the same rules a re-run would produce. Labelling first is what tells the re-run which rules to tighten, so the re-run happens once | [06 §6.10–6.11](06-trace-packs.md) |
| **Decided (2026-12-05).** **Precision by an AI labeller with a blind human audit.** The AI labels every sampled hit. Humans label an engineered audit per stack (half from vague rules, plus headline rules, clear-cut rules and decoys) without seeing the AI's labels. Strata that fail the audit screen go fully to humans. Strata are split into single-source and corroborated hits | Two human raters on every row (the tool's original design); or AI labels with no human check | Two-rater labelling of ~3,000 rows per stack across six stacks isn't feasible. AI labels with measured human agreement are an accepted substitute (Ahmed et al., MSR 2025). Single-source hits are where false alarms change counts. Needs L-1 to L-6 fixed before `apply` | [15](15-known-defects.md) "Labelling tool" |
