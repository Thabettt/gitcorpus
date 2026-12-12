# How the Data Flows (read this first if you're new)

**Date**: 2026-09-29 (updated 2026-10-08; checked against the code 2026-12-03). Companion to `spec.md`, `contracts/search-api.md`, and `findings/06-exhaustive-parameters.md`. No prior GitHub API knowledge assumed — every concept is introduced where it's first used.

**The document set** (read together — what it does, how fast it can go, why it exists, and what else is out there):
- This document — what gitcorpus does and the stages data passes through.
- `corpus-building-efficient-engineering.md` — GitHub's rate meters, the math of what is findable vs. savable, the legal limits, and the batching engine (now built).
- `gitcorpus-vs-seart.md` — how gitcorpus compares to SEART GitHub Search, where each wins, and why gitcorpus fits this project's thesis work.
- `landscape-comparison.md` — the full adjacent-tool landscape and the capability gap that justifies the build.

## The one-paragraph version

You describe what you want in a filter file and click **Find**. gitcorpus checks your filters for mistakes, asks GitHub's live search for matching repositories, fetches full details for each match, applies the filters GitHub itself can't express, enriches the survivors, figures out owner countries, merges everything into one result set, shows it to you, and saves a replayable bundle. Each stage exists because of a specific GitHub limitation — this doc explains every stage and its reason.

## Cast of characters (the only 5 things you must know)

- **GitHub search**: the front door. You send one text string (`q`) with filters inside it (e.g. `language:rust stars:>100`) and get back *thin* repo records: name, description, stars, language, dates. It returns at most 100 per page and 1,000 per query, and silently treats typos as plain words instead of erroring. gitcorpus sends `q` to GitHub's GraphQL `search` connection, which is paid from the GraphQL points meter; the REST endpoint (`GET /search/repositories`, ~30 requests/minute per token) is no longer used by discovery. Full reference: `findings/01-search-repos-parameters.md`.
- **Hydration** (one batched GraphQL request for 29 repos by default, adjustable 1–50, or `GET /repos/{owner}/{repo}` when batching is off): asking for one repo's *full* record — topics, license, exact counts, flags, dates, language bytes. Costs one batched GraphQL call per batch from the points budget, or 1 REST call per repo from the core budget (5,000/hr per token); if a repo fails inside a batch, only that repo falls back to REST. Unchanged repos can be re-fetched nearly free via caching headers (ETag).
- **Virtual filters**: filters GitHub never built (`has_dockerfile`, `min_commits`, `owner_country`). gitcorpus computes them itself per repo, after hydration.
- **Enrichment**: extra detail fetched per repo beyond the full record. Today that is owner country, Dockerfile presence (file trees), commit counts and language bytes. Each costs calls, so it's spent only where a filter or the results need it.
- **Run bundle**: the saved artifact of one Find — your filters + when it ran + what GitHub said + final results. It's how a second device replays your search and how a thesis proves what was measured.

## The journey, stage by stage

```
filters.json → Validate → Live search → Thin matches → Hydrate → Virtual filters
→ Enrich → Geo resolve → Merge + cache → Display → Bundle/export
```

### Stage 0 — Your filters (a file, not a form)

Everything starts as a `filter-spec v1` JSON doc: the `q` string GitHub understands, sort/order/page options, and `virtual` filters only gitcorpus understands. Because it's a file, it travels between devices; because it holds no tokens, it's safe to share. Example: the thesis Rust corpus (`language:rust`, not forks, pushed in range, `min_commits: 100`, `min_loc: 5000`). Contract: `contracts/search-api.md`.

### Stage 1 — Validation (mistakes die here, free)

Before any network call, every qualifier is checked against the documented allowlist. `updated:>2024-01-01` (doesn't exist — correct is `pushed:`) or `is:archive` (correct is `archived:true`) is rejected with a hint, because GitHub would have returned `200 OK` with *unfiltered* results and no error. A passing filter set gets a `filter_hash` fingerprint used for caching and replay. Why this stage exists: GitHub's silent-`200` behavior makes typos the most expensive bug — paid in wrong data, not errors.

### Stage 2 — Live search (thin matches arrive)

The validated `q` goes to GitHub's GraphQL search, in two phases. First a batched planner probes `repositoryCount` for up to 20 date windows per GraphQL query (1 point per query) and bisects every window over the cap until each shard is fetchable; the 1,000-result cap itself is unchanged, and sharding still respects the query's own `created:` constraint (the existing date token is replaced rather than appended — GitHub unions duplicate same-type qualifiers, so appending would make every shard the same query — and the plan stays inside that window, falling back to 2008→today only when the query has no date constraint). The shard-size target follows your `page.per_page × max_pages` budget, capped at 1,000 results per shard; when a query is so broad that a finer plan wouldn't fit `max_shards`, the planner falls back to the 1,000 cap and reports the plan as capped. Second, a pool of `discovery_concurrency` workers (32 by default) fetches the shards, one GraphQL search connection per page of 100. Both phases ride the GraphQL points meter (5,000 points/hr), not the REST search meter; the same 39k-repo shard-and-fetch measured 8.9 s to plan and 59.0 s to fetch — 67.9 s total, ~430–500 points, zero retries (`corpus-building-efficient-engineering.md` §9.4). Each match is thin (see cast above); the `score` field is thrown away immediately — it's relevance *relative to that query*, meaningless to store or sort by later. One honest limit surfaces here: `total_count` is an estimate (it drifts over hours, and search pagination has no stability guarantee — the same request can shift or skip items between runs), so it's displayed as approximate with an `incomplete` flag when timeouts cut a page short. A page that fails retries inline with backoff; a shard that still can't finish is marked incomplete instead of aborting the run. Pacing is per token (the 5,000 points/hour budget is shared with hydration), so concurrent Finds queue with "retry in Ns" instead of failing.

### Stage 3 — Hydration (thin → full, only for candidates)

Each surviving match gets its full record — batched by default (29 aliased repos per GraphQL request by default, bounded concurrency, per-repo REST fallback when one node fails) on a budget separate from search. This is the most expensive stage per repo, so two economies apply: unchanged repos revalidate nearly free (ETag → `304`), and enrichment never starts for repos that later fail virtual filters. A repo renamed since discovery is followed (`301`); a deleted/privatized one becomes a recorded tombstone, not a crash. The same batch already carries the commit count and primary-language bytes, so those filters cost no extra calls.

### Stage 4 — Virtual filters (gitcorpus's own screening room)

Now the filters GitHub can't express run per repo, cheapest first: values already carried by hydration (`min_language_bytes`/`max_language_bytes`, `min_commits`/`max_commits`; `min_loc` is accepted but recorded-only until an estimate tier ships — see `loc-dilemma.md`), then file checks (`has_dockerfile` via one file-tree fetch covering all paths — never one call per file; this same machinery later becomes the agent-detection file channel), then `owner_country` via the geo pipeline. Failures drop with a recorded reason and are counted in the run metadata, so "47 repos matched search, 31 survived filters" is always explainable. The full cost-order table (free → mirrors → single-call → batched → deep) lives in `research.md` D12; the scheduler behind it segments candidates across tokens survivors-first, so even a stopped-early run stays useful.

### Stage 5 — Enrichment (detail only for survivors)

What is enriched today: owner country (Stage 6), Dockerfile presence, commit counts and language bytes; the last two mostly ride the hydration batch. Rules that keep this stage cheap: one file-tree call covers all path questions, and GraphQL batches are used where one query replaces several REST calls. Releases, funding links, discussions, Scorecard linkage and the zero-token package mirrors (ecosyste.ms, deps.dev) were designed for this stage but are not wired. Nothing here is fetched for display you won't show.

### Stage 6 — Geo resolve (free text → country, honestly)

Owner `location` is unstructured human text ("🇩🇪 Berlin", "Lagos", "🌍 remote", often empty). The pipeline from `findings/06-exhaustive-parameters.md §6.1`: flag emojis decode directly to country codes (deterministic, free); text is normalized and split ("Berlin / NYC" → two candidates); an offline city→country gazetteer resolves cities with zero calls; a country-alias table catches variants ("USA", "Nederland"); weak hints (such as blog domain endings) break ties only. Results are cached by normalized string in `geo_cache`. The resolver has a hook for an online geocoder, but runs do not pass one, so resolution is offline today; what the offline rules can't place stays unmatched. Owners with no stored location are fetched from GitHub only when a country filter needs them. Every result stores `{country_iso, confidence, raw_location}` plus an explicit unmatched bucket — an honest unknown beats a confident wrong answer, and downstream filters threshold on confidence.

### Stage 7 — Merge + cache (one result set, many devices)

Survivors merge by immutable repo `id` (never by name — names change on rename/transfer), so the same filter file run on two laptops produces unionable, dedupe-safe sets. Results are stored under `filter_hash`. The JSON API (`GET /vsearch/repos`) keeps a result in memory for 120 seconds, so an identical request inside that window costs zero GitHub calls, and the latest finished run for a filter can be replayed (`GET /vsearch/runs/{filter_hash}`) without calling GitHub. Owner geo results are stored on the owner row and reused across repos.

### Stage 8 — Display (cards with provenance)

Each card shows enriched metadata + virtual-filter badges + owner country with confidence + *when* it was measured (`ran_at`). While a Find is live the page shows its phase, a done/total counter, a percent bar, a phase-relative ETA and a ticking elapsed clock, with a **Stop** button that parks the run as "Stopped" — stopped runs keep their shards and can be resumed. Truncation is always declared: capped-by-1000, timed-out pages, and throttled retries appear as labeled flags, never silent gaps.

### Stage 9 — Bundle and export (the replayable artifact)

The run persists `{filter_hash, ran_at, api_version, total_count, incomplete_flags}` and a per-repo snapshot in `run_items`, and writes a bundle under `runs/<filter_hash>/<run_id>/`: `bundle.json` (whose items carry the raw upstream JSON per repo), `corpus.csv`, and `detections.csv` after detection. `GET /runs/{id}/export` downloads it as `json`, `csv`, `detections`, `detections-json` or `comparison`. Byte-identical reproduction comes from this bundle — re-running the same file later may drift (stars move, repos vanish) and the bundle is what explains the diff. For the thesis, this bundle *is* the replication package's raw layer.

## The exhaustive run (when bounded isn't enough) — still live-only

Everything above is the per-Find live flow. For exhaustive coverage the *same* live run scales up: more date-range shards and higher caps (the corpus-build preset), all executed on the go at `ran_at`. (An ID-cursor `since` backfill was designed for this, and its scanner exists, but its runner is quarantined and not reachable from the console.) There is no second background path, no watermarks, no tails. A bounded Find answers "top matches right now"; an exhaustive run answers "everything matching right now, fetched live." If it hits the run deadline or is stopped mid-flight it ends gracefully as partial or stopped and stays resumable — in-flight shards are left pending, and transient page failures retry inline; a shard that still can't finish is marked incomplete rather than aborting the run. Both feed the same display and bundle stages.

## Optional epilogue: cloning (never required)

Fetching never clones. If you want code on disk — for the thesis detection stage or just to read offline — the Clone control takes a count (top-N by current sort) and a mode (`shallow`, `file_only` or `windowed`), previews the disk estimate from stored sizes, warns on low disk, then clones into `clones/<filter_hash>/<run_id>/<owner__repo>/`. (Detection runs with the `git` or `hybrid` source make their own clones; that is separate from this control.) Retries skip finished repos; progress lands in run metadata. Zero clones is a complete, valid run — cloning is an epilogue for later stages, not part of the Find.

## Thesis-corpus worked example (Rust adoption study)

Filters: `language:rust fork:false pushed:>2024-09-29` + virtual `min_commits: 100, min_loc: 5000` + frame `{buckets, attrition: count, size_splits, study_window}`. Find runs the live flow above. Detection is built: a detection run applies a frozen trace pack to a finished search (API, `git` or `hybrid` source), and Analysis and Compare stacks report on it. The rest of this paragraph is the original thesis plan; BigQuery history, crates.io linkage, the Egypt snowball and the validation sampler are not built. Planned order: frozen trace-pack applied (guidance content fetched, generic weights, exclusions) → windowed commit history (BigQuery primary, adoption-date + ratios) → PR channel (branch/label/outcome, Codex rule) → file inventory (list + `.gitignore` scan, two-clone strategy) → crates.io linkage → Egypt snowball (seed → frontier → fallback) in parallel → validation sampler exports n=400 with κ + Chapman. Raw upstream JSON per repo is stored throughout — that store *is* the replication package's raw layer, and the frozen pack + frame config in the bundle is what makes the Rust numbers comparable with the other five stacks.

## Where to go next

- Run it: `quickstart.md` (golden-org validation with evidence to record).
- Build history: `tasks.md` T001→T039 (the original task list).
- Settle behavior: `contracts/search-api.md` (params, translation table, errors).
- Understand any attribute: `findings/06-exhaustive-parameters.md` (the master matrix).
- Know the limits: `findings/05-research-gaps.md` (what breaks, audited).
- Go faster: `corpus-building-efficient-engineering.md` (meters, the touches rule, strategies, GraphQL batching design).
- Compare tools: `gitcorpus-vs-seart.md` (shared research catalog vs. live evidence-producing instrument).
- Survey the market: `landscape-comparison.md` (adjacent tools and the capability gap).
