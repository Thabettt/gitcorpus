# 13 — Run #166, minute by minute

[← index](README.md) · [← 12 Quality gates](12-quality-gates.md) · [14 Decision ledger →](14-decision-ledger.md)

This file replays detection run #166 over corpus #87 from button press to analysis page, using the database (`runs`, `run_items`, `detection_evidence`, `detection_repo_filters`, `audit_log`, `analysis_snapshots`, `app_settings`) and the bundle on disk. Each step links to the file that explains the mechanism; this file only carries the numbers and the order of events.

---

## 13.1 Before the run

- **Corpus**: run #87, `find`/import of `repos_rust.csv`, 17,757 rows, 72 placeholder ids, 2,596 rows without a stored default branch ([05](05-corpora-and-imports.md)).
- **Pack**: `2026-11-15`, frozen 2026-11-15 02:04 — 108 families, 521 rules, 107 rejections, roster 91, 9 channels (`hidden_ref` opt-in) ([06](06-trace-packs.md)).
- **Settings** (`app_settings`, last saved 2026-11-13 03:41): `detect_token_mode = pool4`, `detect_concurrency = 64`, `limiter_max_concurrent = 18`, `request_deadline_seconds = 86,400` ([01 §1.8](01-runtime-substrate.md)).
- **Credentials**: four tokens in `GITHUB_TOKENS` (fingerprints `324662332ca6`, `7258e26b9099`, `d6d7c77be3af`, `4a4d5813d59b`).
- **History that day**: #163 (03:59–09:35, cancelled), #164 (09:36–12:37) and #165 (12:39–15:35) both `failed: orphaned: process restarted` — the server restarted under them, and `recover_orphaned_runs` marked them on the next boot ([01 §1.1](01-runtime-substrate.md)). #165, in full mode, measured the 8.5 file REST calls per repo that motivated **fast mode** ([07 §7.6](07-api-detection.md)).

## 13.2 Submit (15:38:35)

`POST /detections/from/87` with pack `2026-11-15`, all agents, the eight default channels, no limit, source `api`, scan mode `fast`. Validation passes ([09 §9.7](09-detection-persistence-and-exports.md)); all-agents is stored as `agents: null`. The options page had estimated **6.17 h, latency-bound** (quota bound 5.79 h; 53,271 REST calls; 106,542 GraphQL points) ([07 §7.9](07-api-detection.md)).

`create_run(kind="detect", source_run_id=87)` → run **166**, `filter_hash = a3a3022e2fd5538de7a7526346121a569f061d094a17b4b56111de71e0c137a0` (SHA-256 of the canonical detect spec, including `"scan_mode": "fast"`). Executor job queued at priority 1; `execute_run` sets `running`, `started_at = 15:38:35.91`, binds cancellation and progress ([01 §1.3](01-runtime-substrate.md)).

## 13.3 Runner setup (seconds 0–6)

`build_detect_runner` → parse spec → load settings → `load_frozen("2026-11-15")` → channels ∩ pack channels (unchanged, 8) → `pool4` branch:
- `token_mode_error("pool4", 4)` → OK.
- `_build_detection_token_pool`: one Redis limiter with `max_concurrent = min(18, 3) = 3` per identity; one shared `AuditBuffer`; four `httpx` clients; cost profile `{core: 3.0, graphql: 6.0}`.
- `preflight()`: 4 × (`GET /user` + GraphQL `viewer`/`rateLimit`) — 8 responses (the pool's 101,197 total minus the run's 101,189 audited detection responses); four distinct logins confirmed.
- `DetectConfig(concurrency = min(64, 4 × 3) = 12, deadline 86,400 s, pool_stats_reporter every 5 s)`.

`run_detection` binds a 24 h `Deadline` to the limiter and loads candidates: 17,757 rows of run #87 `COALESCE`d with `repos`, public only, ordered by stars desc → `ultraworkers/claw-code` (195,208 ★), `farion1231/cc-switch` (140,469), `openai/codex` (128,029) first, the 4-star tail last. Progress `detecting 0 / 17,757`.

## 13.4 The first 22 minutes: starting on drained budgets (15:38–16:00)

The first `detect:file` response arrives at 15:38:41.6, the first history query at 15:38:45.7, the first PR query at 15:38:54.5.

The same four accounts had been scanning since 03:59, so the run began inside an hour window whose core budget the previous attempt had already spent: `detect:file` responses in the 15:00 hour show `x-ratelimit-remaining` as low as **400** — exactly `TOKEN_RESERVE` — on three of the four identities (min 400/401/401/413). The pool's `_available_at` refused to dispatch below `reserve + cost` and its `_dispatch_interval` paced each identity to its remaining usable budget until the reset ([07 §7.3](07-api-detection.md)). No 403 was triggered; throughput simply ran low: **717 issue queries** in the 15:30 half-hour bucket vs ~1,800 per half hour once the windows reset (`audit_log`, `detect:issues` per 30-min bucket).

## 13.5 Steady state (16:00–20:30)

| 30-min bucket | issue queries | avg issue latency | min GraphQL remaining |
|---|---:|---:|---:|
| 16:00 | 1,765 | 891 ms | 2,576 |
| 16:30 | 1,798 | 761 ms | 1,870 |
| 17:00 | 1,802 | 716 ms | 2,379 |
| 17:30 | 1,821 | 664 ms | 1,563 |
| 18:00 | 1,649 | 656 ms | 2,292 |
| 18:30 | 1,651 | 631 ms | 1,670 |
| 19:00 | 1,680 | 663 ms | 2,430 |
| 19:30 | 1,647 | 657 ms | 1,799 |
| 20:00 | 1,497 | 667 ms | 2,483 |
| 20:30 | 1,450 | 687 ms | 1,902 |
| 21:00 | 787 | 692 ms | 3,443 |

≈ 1,650–1,820 repos per half hour ≈ **55–61 repos/min** through the middle of the run (one issue query per repo scan, plus identity retries). Averaged over the run that is 5.67 h × 12 slots ÷ 17,757 repos ≈ **13.8 s per repo per slot**, just under the 15 s measured on run #155.

**What limited throughput** (re-measured from `audit_log` on 2026-12-06; the options page had called the run latency-bound, and it was not):

- **GitHub latency did not fill the slots.** Summed request time used 47–62% of the 12 slots' capacity through the steady state (73% only in the 20:30 bucket). Requests in flight per identity averaged **1.4–1.9 of 3**; all three slots were in a request at once only **14–28%** of the time, rising to 37–42% in the last hour.
- **The pacer's budget rate bound much of the time.** Applying `_resource_interval` to each response's `x-ratelimit-remaining`/`reset` gives the dispatch rate the pool allowed. Per identity per 10-minute window (120 windows, 16:00–21:00), actual dispatches ran at **81–100% of that rate in 46 windows**, 60–80% in 33, and under 60% in 41. In the first window the core budget sat at the reserve and pacing alone set the speed (§13.4).
- **The remainder is client-side time per repo** (parsing, rule matching, evidence writes while a lease is held) and the per-slot step-downs after 5xx.
- **GitHub kept two GraphQL counters per token.** Every identity shows two GraphQL `x-ratelimit-reset` values about 6 s apart in each hour (12–14 windows per identity over 5.7 h against 7 for `core`). Each counter started near 0 and climbed to about 3,000–3,400 independently, so one token spent **≈ 6,700 points in the 16:40–17:40 hour** while `x-ratelimit-limit` read 5,000. GitHub doesn't document this. It is why "remaining" never fell below ~1,560 even though GitHub charged ≈ 7 points per repo (≈ 124,000 over the run, matching the 126,799-point ledger). With a single counter, 4 × 4,600 usable points ÷ 7 per repo would cap the run at ≈ 2,600 repos/h, or **≈ 6.8 h** for this corpus.

So `MEASURED_SECONDS_PER_REPO` is an empirical rate for this pool and pack, not a latency floor, and lower network latency would buy little.

Per-repo request pattern (sequential within a repo, [07 §7.5](07-api-detection.md)): tree (+ `GET /repos` when no default branch is stored; + root listing when truncated) → `.gitignore` → targeted content probes → history → PRs → issues.

**What the audit log recorded, by phase** (101,189 responses tied to run 166):

| Phase | Responses | Status mix | p50 / p95 latency | GraphQL points (`field_stats.points`) |
|---|---:|---|---|---:|
| `detect:file` | 46,770 | 200 ×45,450 · **301 ×982** (renamed repos; followed by the client) · 404 ×335 · 500 ×3 | 445 / 1,628 ms | — (REST) |
| `detect:prs` | 18,308 | 200 ×18,160 · 5xx ×148 | **2,279 / 11,101 ms** | 72,424 over 18,118 responses (**≈ 4.0 points each**) |
| `detect:issues` | 18,264 | 200 ×18,264 | 549 / 1,765 ms | 36,528 (2 each) |
| `detect:history` | 17,847 | 200 ×17,847 | 976 / 3,517 ms | 17,847 (1 each) |

Three engineering facts fall out of this table:

1. **The PR query is the long pole** (p95 11 s) and the only source of 5xx (148) — exactly why `_fetch_pr_payload` has the 50/25/10 paged fallback, and why the pool steps an identity's `active_limit` down on 5xx (151 transient hits in total). It is the slowest single request, but at p50 2.3 s it is a minority of the 13.8 s per repo per slot (see "What limited throughput" above).
2. **The PR query costs ~4 points, not the 3 the cost profile assumes.** Total GraphQL spend was **126,799 points** vs the estimate's 106,542 (+19%). The run still finished under the estimate only because GitHub kept two GraphQL counters per token (see "What limited throughput" above). The pacing profile under-prices PR queries for v2 packs, whose PR query includes `reviews(first: 50)` ([15](15-known-defects.md) D-12).
3. **Content caps were enforced after download.** The file phase recorded **zero `206 Partial Content`** responses: GitHub served whole files despite the `Range: bytes=0-131071` header, and the 28 "content exceeds 131072-byte cap" notes came from the post-fetch length check in `_probe_content` ([07 §7.6](07-api-detection.md)). The cap still protects parsing; it does not save bandwidth.

## 13.6 Per-repo commits (throughout)

Every completed repo commits, in one transaction: its evidence rows, its facets, and its run item with the document ([09 §9.1](09-detection-persistence-and-exports.md)). The hits are then dropped from memory. Over the run this wrote **756,215** evidence rows (14,416 repos with any row; 249 distinct rules; 62 families) and **38,628** facets.

Identity retries ([07 §7.5](07-api-detection.md)): 18,623 dispatches for 17,757 repos → **866 re-leases**, mostly the 179 dead repos (each tried on all four identities because a 404 is identity-scoped) and the 20 stale-default-branch repos.

## 13.7 Finish (21:16–21:18)

- Last API responses: `detect:file` 21:16:12, `detect:issues` 21:16:34.85.
- `audit_buffer.flush()`; final pool stats: every identity at `active_limit 3`, **0 secondary hits**, transient hits 21/42/46/42, core remaining 3,841–4,007, GraphQL remaining 3,443–3,604, global cooldown 0.
- `partial = True` — not only because of the oversized `AGENTS.md`: 179 dead repos, 20 stale-ref file 404s, 20 `KeyError: 'path'` crashes and 28 capped files all mark channels `partial`/`unavailable` ([07 §7.4](07-api-detection.md), [15](15-known-defects.md)).
- `_annotate_payload_countries`: 8,488 of 17,757 repos get a country from stored owner signals ([04 §4.4](04-geo-resolution.md)).
- Executor: `writing` phase — `_snapshot_items` deletes and re-inserts 17,757 run items in **8.02 s**; bundle written at `ran_at = 2026-11-15T19:16:44Z` (21:16:44 local): `bundle.json` 83.5 MB, `corpus.csv` 1.7 MB, `detections.csv` 443.5 MB streamed from the DB, finished at 21:18 ([09 §9.4](09-detection-persistence-and-exports.md)).
- Run row: `status = partial`, `incomplete_shards = 1` (a boolean), `total_count = fetched = inserted = 17,757`, `finished_at = 21:18:42.57`. **Wall time 5 h 40 m 07 s** vs the 6.17 h estimate.
- `refresh_analysis_snapshot`: schema `analysis-2026-11-11-v6`, generated 21:19:26.9, `build_seconds = 44.26`, 174 KB ([10 §10.4](10-analysis.md)).

## 13.8 What the run concluded (and how much to trust it)

| Finding | Value | Read with |
|---|---|---|
| Repos with ≥ 1 currently present agent family | 12,974 / 17,757 (73.1%); 74.0% of readable | v2 "current presence" definition ([07 §7.7](07-api-detection.md)), as stored |
| Coding-agent adoption, the two bounds decided 2026-12-05 | 12,704 (71.5%) configured or used; 10,033 (56.5%) with evidence of use | #166's stored evidence replayed through PR #6's projection with the `2026-12-01` filing ([07 §7.8](07-api-detection.md), [14 §14.9](14-decision-ledger.md)); the stored summary keeps the broad count |
| Most common family | Claude Code, 10,941 repos (61.6%) | 97.7% of those repos can't be attributed to one Claude product ([06 §6.11](06-trace-packs.md)) |
| Others | Codex 3,994 · Copilot 1,579 · Cursor 1,579 · CodeRabbit 1,143 · Gemini/Antigravity 782 · OpenCode 632 · Devin 375 · Serena 277 (adjacent) · Pi 217 | Amp's 216 includes ~142 repos resting only on `AGENT.md` (0/30 supportive in the spot audit) |
| Overall commit ratio, last 100 commits | 0.1826 → "consistent" | window, not history; noise and bot commits excluded |
| Adoption levels | none 56.7% · limited 9.5% · consistent 8.8% · pervasive 25.0% | `experimental` unreachable at window 100 |
| Earliest dated signal | 2024-11-19T04:14:05Z | bounded observation, not first use |
| Country coverage | 47.8% | self-reported owner location, inferred conservatively |

Known corrections pending: rebuilding #166 under pack `2026-12-01` would change *ever observed* 29,871 → 29,888, *currently configured* 14,123 → 14,140, *historical activity* 243 → 104, *legacy markers* 223 → 84, and repos with `family_id = 'aider'` 429 → 48, leaving repos-with-signal at 12,974 ([06 §6.10](06-trace-packs.md)). D-1 and D-2 are fixed (PR #6). The 20 crashed repos were rescanned on 2026-12-05 as run #175 (import run #174; #166's settings, one token, code `e5f977e`): no crash, one repo gone, 19 with signal and 17 with evidence of use, so #166 plus #175 gives 12,723 (71.7%) and 10,050 (56.6%). The 20 stale-ref repos have not been rescanned. The rebuild is superseded by the cluster's plan of one confirmatory re-run on the post-labelling pack ([06 §6.10](06-trace-packs.md)).
