# gitcorpus

**Live-only GitHub repository discovery for evidence-backed research corpora.**

[![CI](https://github.com/Thabettt/gitcorpus/actions/workflows/ci.yml/badge.svg)](https://github.com/Thabettt/gitcorpus/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
![PostgreSQL 17+](https://img.shields.io/badge/PostgreSQL-17%2B-336791?logo=postgresql&logoColor=white)
![Status: research prototype](https://img.shields.io/badge/status-research%20prototype-orange)

> This is a research prototype, not production software. CI runs on pushes to `main` and on pull requests.

**New here?** Read [The one-paragraph version](#the-one-paragraph-version), then [Why this exists](#why-this-exists) and [Why not just script the GitHub API?](#why-not-just-script-the-github-api). Those three answer "what is this and do I need it." Everything after that is reference.

## Table of contents

- [The one-paragraph version](#the-one-paragraph-version)
- [Why this exists](#why-this-exists)
- [Cast of characters (the five things to know)](#cast-of-characters-the-five-things-to-know)
- [The journey, stage by stage](#the-journey-stage-by-stage)
- [Why not just script the GitHub API?](#why-not-just-script-the-github-api)
- [How this relates to existing tools](#how-this-relates-to-existing-tools)
- [What's in the box](#whats-in-the-box)
- [How it's built](#how-its-built)
- [Data model and run artifacts](#data-model-and-run-artifacts)
- [Getting it running](#getting-it-running)
- [Using gitcorpus](#using-gitcorpus)
- [Testing, linting, and type checking](#testing-linting-and-type-checking)
- [Being a good citizen](#being-a-good-citizen)
- [Where the project is today](#where-the-project-is-today)
- [Glossary](#glossary)
- [Documentation map](#documentation-map)
- [License](#license)

---

## The one-paragraph version

You describe what you want in a filter — an ordinary GitHub search query plus the filters GitHub never built, like "has a Dockerfile" or "owner is in Germany." gitcorpus checks that filter for mistakes *before spending a single API call*, asks GitHub's live search for matching repositories, follows that search past the 1,000-result wall by slicing the query until every slice fits, saves each candidate's full current details, drops the ones that fail your own filters, resolves owner countries, merges everything by immutable repo `id`, shows it to you with its provenance, and freezes the whole run into a bundle you can replay, compare, export, and cite. Every stage exists because of a specific GitHub limitation, and this README explains each one where it comes up.

The design principle behind all of it: **live-only**. A run measures GitHub as it is at that moment (`ran_at`). There are no background pollers, no stale indexes, no watermarks, and nothing to keep alive between measurements. When you want a corpus, you take a fresh measurement and you keep the evidence.

## Why this exists

GitHub's repository search looks like a friendly little API call. It is actually a front door with a very small lobby, and most crawlers find that out the hard way:

- **The lobby holds 1,000 people.** No single query can return more than 1,000 results, no matter how many pages you ask for. Past result 1,000, GitHub's REST search returns an error (`422`), not more pages, and gitcorpus's GraphQL discovery is kept under the same ceiling rather than pushed past it. Ranking also considers at most ~4,000 matching repos, so a very broad query can't even *see* the whole crowd. The only way through is to slice the query into smaller pieces (by creation date, usually) until each piece fits — a technique called **sharding**.
- **There are two prepaid meters, and they are small.** Visiting a repo for its full details spends the *main* meter (5,000 requests/hour) — or the *GraphQL points* meter (5,000 points/hour) when details are fetched in batches, which is the default. Discovery spends that same points meter now: shard-planning count probes are batched (up to 20 windows per query, 1 point per query) and result pages are one GraphQL search connection per request, so the REST search meter (30 requests/minute) is not touched at all — the `since` cursor scan and org/user enumeration run on the core REST meter (5,000/hr) instead. On top of those sit GitHub's anti-abuse ("secondary") limits, which punish bursting but never punish steady pacing. Details and the arithmetic live in [`design/corpus-building-efficient-engineering.md`](design/corpus-building-efficient-engineering.md); the measured 67.9-second, 38,969-repo discovery ledger is §9.4.
- **All filtering lives inside one text string.** GitHub supports a closed set of `qualifier:value` filters inside `q`, and nothing else. There is no server-side "has a Dockerfile," no "owner located in Germany," no "at least 100 commits." Those questions have to be answered locally, one repo at a time — after you've paid to fetch the repo.
- **Typos fail silently.** Type `updated:>2024` (the real qualifier is `pushed:`) and GitHub answers `200 OK` with your filter treated as *plain search text*. You get wrong data and no error. This is why validation is the very first stage of a run.
- **The search index lags pushes, and `total_count` is an estimate.** GitHub says so in its docs, and search pagination carries no stability guarantee at all — identical paginated requests can shift or skip items between runs. That's why gitcorpus labels incompleteness instead of hiding it, and why the same filter can return a slightly different set hours later.
- **Repos change underneath you.** They rename, transfer, get deleted, or go private. Search never tells you which. gitcorpus keys everything on the immutable `id`, follows renames, and records deletions as tombstones.

A one-off script can answer "show me some Rust repos." It cannot answer *"give me the complete set of Rust repos matching this frame as of today, with the Dockerfile, owner-country, and commit-count filters applied, plus the evidence to defend every row."* That second question is the one this project exists for.

## Cast of characters (the five things to know)

These five concepts recur everywhere, so here they are once, in plain words. No prior GitHub API knowledge is assumed.

- **GitHub search** (`GET /search/repositories`, or the GraphQL `search` connection gitcorpus uses) — the front door. You send one text string (`q`) with filters inside it (e.g. `language:rust stars:>100`) and get back *thin* records: name, description, stars, language, dates, plus a `score`. It returns at most 100 per page and 1,000 per query, allows ~30 requests/minute per token on REST, silently treats typos as words, and excludes forks unless you ask (`fork:true` to include them, `fork:only` for forks alone). gitcorpus reaches it through GraphQL (points meter); the `since` scan and org/user enumeration use the core REST meter (5,000/hr) — no 1,000-result cap on those endpoints — so the 30/minute search endpoint is no longer used. Reference: [`findings/01-search-repos-parameters.md`](findings/01-search-repos-parameters.md).
- **Hydration** (`GET /repos/{owner}/{repo}`) — asking for one repo's *full* current record: topics, license, exact counts, flags, dates, language bytes. Costs one call per repo from the separate 5,000/hour main meter — or, by default, one batched GraphQL request per 29 repos (configurable 1–50) on the points meter. Unchanged repos can be re-fetched almost free via caching headers (ETag). **This is not cloning** — no files are downloaded.
- **Virtual filters** — the filters GitHub never built (`has_dockerfile`, `min_commits`, `owner_country`, …). gitcorpus computes them itself, per repo, after hydration, cheapest first.
- **Enrichment** — extra detail fetched per repo beyond the full record: today that means file presence (file trees), owner location, commit counts, and primary-language bytes. Each answer costs calls, so enrichment is spent only on repos that survived your filters.
- **Run bundle** — the saved artifact of one search: your filters, when it ran, what GitHub said, what survived, and the raw upstream responses behind it. It is how a second device replays your search and how a study proves what was measured.

## The journey, stage by stage

Here is the whole pipeline at a glance, then each stage with its reason for existing.

```
filters.json → Validate → Live search → Thin matches → Hydrate → Virtual filters
→ Enrich → Geo resolve → Merge + cache → Display → Bundle/export
```

**Stage 0 — Your filters (a file, not just a form).** Everything starts as a `filter-spec v1` JSON document: the `q` string GitHub understands, sort/order/page options, and `virtual` filters only gitcorpus understands. Because it's a file, it travels between devices; because it holds no tokens, it's safe to share. The console's "Download as JSON" produces exactly this document, and "Upload and run" accepts it.

**Stage 1 — Validation (mistakes die here, free).** Before any network call, every qualifier is checked against the documented allowlist. `updated:>2024-01-01` (doesn't exist — the real qualifier is `pushed:`) or `is:archive` (the real one is `archived:true`) is rejected with a hint, because GitHub would have returned `200 OK` with *unfiltered* results and no error at all. A passing filter set gets a `filter_hash` fingerprint used for caching and replay. *Why this stage exists:* GitHub's silent-`200` behavior makes typos the most expensive kind of bug — paid in wrong data, not errors.

**Stage 2 — Live search (thin matches arrive).** The validated `q` goes to GitHub's GraphQL search. A planner first probes `repositoryCount` in batches — up to 20 date windows per query, 1 point per query — and bisects every window over the cap until each shard is fetchable. Then a pool of `discovery_concurrency` workers (32 by default) fetches the shards, one GraphQL search connection per page of 100. Each match is thin; its `score` is discarded immediately, because that score is relevance *relative to that one query* and meaningless to store or sort by later. Two honest limits surface here: the 1,000-result cap is unchanged, so broad queries are narrowed by recursive `created:` bisection rather than forced; and `total_count` is approximate, so it is displayed as an estimate with an `incomplete` flag when a timeout cuts a page short.

**Stage 3 — Hydration (thin → full, candidates only).** Each surviving match gets its full current record — batched by default (29 aliased repos per GraphQL request unless you change the batch size, with per-repo REST fallback when one node fails). This is the most expensive stage per repo, so two economies apply: unchanged repos revalidate almost free (ETag → `304`, which GitHub documents as not counting against the primary limit), and nothing downstream starts for repos that will fail a later filter. A repo renamed since discovery is followed (`301`); a deleted or privatized one becomes a recorded tombstone, not a crash.

**Stage 4 — Virtual filters (gitcorpus's own screening room).** Now the filters GitHub can't express run, cheapest first: counts already in the hydrated record (`min_stars`, `team_topic`, `min_language_bytes`/`max_language_bytes`), then commit counts (`min_commits`/`max_commits`), then file checks (`has_dockerfile` via one recursive file-tree call covering every path question — never one call per file), then `owner_country` via the geo pipeline. Failures drop with a recorded reason and are counted in the run metadata, so "47 repos matched search, 31 survived filters" is always explainable.

**Stage 5 — Enrichment (detail only for survivors).** Stages 4 and 5 run as one cost-ordered pass in the code: each repo is checked against the cheapest remaining filter first, and a repo that fails stops spending calls. The rules that keep this cheap: one file-tree call answers all path questions, a GraphQL file-presence batch goes first, owner locations are fetched in GraphQL batches, and commit counts and language bytes reuse what hydration already returned. Nothing is fetched for a filter you didn't ask for. (The cost planner also reserves slots for funding, discussions, sponsors, CI, coverage, and LOC; none of those are wired to a fetcher yet, and `min_loc`/`max_loc` are flagged as unenforceable.)

**Stage 6 — Geo resolve (free text → country, honestly).** Owner `location` is unstructured human text: `"🇩🇪 Berlin"`, `"Lagos"`, `"🌍 remote"`, often empty. The pipeline validates flag emojis, folds Latin accents without damaging other scripts, separates country names from subdivision and city evidence, and resolves exact city names through a curated table plus an offline GeoNames gazetteer. Country, city, subdivision, and trailing-code signals must agree; conflicting flags or multi-country profiles remain unmatched instead of selecting the first place. A geocoder and ccTLD/timezone hints are lower-confidence optional fallbacks. Every result stores `{country_iso, confidence, raw_location}` and the resolver version is persisted with cache and owner rows, so changed rules cannot reuse stale classifications. An honest unknown beats a confident wrong answer.

**Stage 7 — Merge + cache (one result set, many devices).** Survivors merge by immutable repo `id` — never by name, because names change on rename or transfer — so the same filter file run on two laptops produces unionable, dedupe-safe sets. The merged set caches under its `filter_hash` briefly: an identical search minutes later costs zero GitHub calls.

**Stage 8 — Display (cards with provenance).** Each row shows its metadata, virtual-filter outcomes, owner country with confidence, and *when* it was measured (`ran_at`). Truncation is always declared: capped-by-1,000, timed-out pages, budget stops, plan/page caps, incomplete or retry-exhausted shards, unique under-coverage (`collected < ~total_count`), tombstones, unresolved hydration, and unenforceable filters appear as labeled warnings, never as silent gaps.

**Stage 9 — Bundle and export (the replayable artifact).** The run persists its filter hash, `ran_at`, API version, uniform counts, and the raw upstream JSON per repo. Export downloads it as JSON or CSV. Byte-identical reproduction comes from this bundle — re-running the same file later may drift (stars move, repos vanish), and the bundle is what explains the difference. For research use, this bundle *is* the replication package's raw layer.

And a closing note on scale: none of the above changes when a run gets big. An exhaustive run is the *same* live flow with more shards; it is not a second, background pipeline.

## Why not just script the GitHub API?

Fair question, and the honest answer starts on your side of the table: **for a one-off sample, you should just script it.** This is the right tool for "show me some repos":

```bash
gh search repos 'language:rust stars:>100' --limit 100 --json fullName,stargazersCount
```

Here is what quietly changes when the output has to be a complete, defensible corpus:

| The script | What happens at scale | What gitcorpus adds |
|---|---|---|
| One query, first page(s) | Result 1,001 returns `422`; `total_count` is approximate | Recursive `created:` bisection inside your own date window (the date token is replaced, never appended — GitHub unions duplicate same-type qualifiers), batched GraphQL count probes, parallel page fetching with inline retry, coverage counters |
| A straight request loop | 30 search req/min; 403/429/422 mean three different things | Per-bucket Redis pacing from response headers; a classifier for retry-after / reset-wait / backoff / fix / fail-loud; multi-token support |
| No file/geo/commit filters server-side | You fetch thousands of repos to answer one file question | Cost-ordered enrichment: GraphQL file-presence batches, trees API, owner geo resolver, commit counts — cheap screens first, survivors only |
| `owner/name` as the key | Renames and transfers silently fork your data | Immutable `id` primary key, `full_name_history`, `301` follow, `404` tombstones |
| "It worked on my machine Tuesday" | You cannot reproduce last week's sample | Filter-spec hash, frozen bundles with raw upstream evidence, replay, run-to-run diff |
| Crash = start over | A long run fails at hour three | Orphan recovery, Stop/resume (failed, partial, and stopped runs; re-fetches from the start, safely), live phase progress with ETA, a quality report per run |
| No telemetry | You cannot show what you spent or when | Per-request audit log (rate-limit headers, status, latency, token fingerprint) and SLO dashboards |

The honest summary: **a script answers a query; gitcorpus produces a corpus you can defend.** If you only need the query, stay with the script — genuinely.

## How this relates to existing tools

The same question has another form: *"why not use the tool that already exists?"* The landscape splits into four families, and each is good at its slice:

| Family | Examples | What they provide | What they cannot do |
|---|---|---|---|
| Pre-crawled research catalogs | SEART GitHub Search + Data Hub | A queryable database of ~1.9M continuously crawled repos | Fixed columns, a 10-star floor, crawl-time freshness (not yours), no file/geo filters, no per-run evidence |
| Offline archives at ecosystem scale | World of Code, GH Archive, BigQuery GitHub data | Raw historical objects and events at enormous scale | Monthly snapshots or raw events, not live filtered selection with today's metadata |
| Analytics dashboards | OSS Insight, DevStats | Aggregated trends and rankings | Aggregate answers, not frozen per-repo corpora |
| Thin API wrappers | `gh search repos`, MCP/assistant connectors | Ergonomic pass-through with JSON output | The same 1,000-result cap, no virtual filters, no persistence, no evidence bundle |

gitcorpus targets the intersection none of them covers: **live measurement at a chosen `ran_at`, arbitrary filters including file presence and owner location, coverage below the 10-star floor, frozen per-run evidence with raw upstream responses, audited pacing, and coding-agent detection.** For a standard off-the-shelf sample, SEART is genuinely the better choice; for ecosystem-scale history, use World of Code. The full honest comparison, including a capability matrix and the case for building rather than adopting, lives in [`design/landscape-comparison.md`](design/landscape-comparison.md) and [`design/gitcorpus-vs-seart.md`](design/gitcorpus-vs-seart.md).

## What's in the box

### Discovery

- **Sharded live search.** gitcorpus slices your query by `created:` date ranges until every shard is under GitHub's 1,000-result cap, then fetches each shard with one GraphQL search connection per page (`first: 100`, up to `max_pages` pages) from a pool of `discovery_concurrency` workers (32 by default). Planning counts are batched GraphQL probes — up to 20 windows per query, 1 point per query — so the whole engine rides the GraphQL points meter (5,000 points/hr) and the REST search meter is not touched. The plan lives inside your own `created:` window (only a dateless query falls back to 2008→today), and every child replaces the date token rather than appending a second one — GitHub unions duplicate same-type qualifiers, so appending would never let a plan converge. A window that can't be narrowed below the cap even at one day is still fetched and flagged incomplete rather than dropped; a failed page retries inline with backoff, and a shard that still can't finish is marked `incomplete` instead of aborting the run; a run deadline stops discovery gracefully so the work stays resumable. Every shard records its `total_count`, fetched count, and state (`pending/active/done/incomplete`). One accepted cost: discovery upserts rewrite the full row from the lean fields, so a run with `max_hydrate < max_candidates` can replace previously hydrated detail for repos outside the hydrate window — the bounds of that overwrite are recorded in the [discovery spec](docs/superpowers/specs/2026-10-08-graphql-discovery-design.md) §3.
- **A validation gate with teeth.** Every qualifier is checked against the documented allowlist with typo hints; a "delta test" in the test suite proves filtering actually narrows results, so a silent `200` can never masquerade as filtering.
- **Org and user enumeration** (`GET /orgs/{org}/repos`, `GET /users/{u}/repos`) is implemented and tested for single-scope jobs; `GET /repositories?since=` cursor scanning exists too. Both are currently quarantined from the console (see [Where the project is today](#where-the-project-is-today)).

### Storage and lifecycle

- Repos are keyed on the immutable `id BIGINT`, with `full_name` unique, a `full_name_history` log for renames, and `deleted_at` tombstones for deletions and privatizations.
- Revalidation follows `301`s and tombstones `404`s instead of letting rows vanish or fork.
- Upserts are batched `INSERT ... ON CONFLICT DO UPDATE`; a COPY-based bulk path exists in the code but is quarantined as unused.

### Hydration and enrichment

- **Two hydration paths:** REST `GET /repos/{full_name}` with ETag/`If-None-Match`, and aliased GraphQL batches (29 repos by default, `graphql_batch_size` 1–50) with automatic per-repo REST fallback — so one bad repo never poisons its neighbours. Batches run with bounded concurrency (`limiter_max_concurrent`, capped at 32 for hydration; the optional adaptive controller can tune the window), and the same query carries language bytes and watcher counts, so no extra `/languages` call is spent.
- Commit counts come from GraphQL `defaultBranchRef.target.history.totalCount` or REST `Link: rel=last`.
- File presence is answered by a GraphQL batch first, with the recursive Git Trees API as fallback — never N× `contents` loops. When a recursive tree is truncated and the path isn't found, the non-recursive root listing is merged in; if presence still can't be proven, the repo is skipped with a warning rather than silently filtered out.
- Owner locations resolve through the offline gazetteer described in [Stage 6](#the-journey-stage-by-stage) and cache per location in `geo_cache`. The broad city fallback is supplied by `geonamescache` from [GeoNames](https://www.geonames.org/) data (CC BY 4.0); only exact city names are used, and conflicting city/country/region evidence is left unmatched.
- The cost planner orders all of this record → mirror → single → batched → deep, and the run records per-field source and calls spent.

### Virtual filters

All are validated locally with actionable hints; the table says where each is enforced.

| Filter | Type | How it is enforced |
|---|---|---|
| `min_stars` | integer ≥ 0 | Translated to `stars:>=N` in the GitHub query |
| `team_topic` | topic slug (`^[a-z0-9][a-z0-9-]{0,49}$`) | Translated to `topic:x` |
| `has_dockerfile` | boolean | File-presence batch (GraphQL → trees fallback) |
| `owner_country` | ISO 3166-1 alpha-2 (e.g. `DE`) | Owner location → geo resolver → confidence tier |
| `min_geo_confidence` | `exact-iso` \| `name` \| `region` \| `gazetteer-city` \| `geocoder` \| `weak` (default `gazetteer-city`) | Confidence floor for `owner_country` |
| `min_commits` / `max_commits` | integer ≥ 0 | Hydrated default-branch commit count |
| `min_language_bytes` / `max_language_bytes` | integer ≥ 0 | Primary-language byte size carried by the hydration query (no extra call) |
| `min_loc` / `max_loc` | integer ≥ 0 | **Recorded only — not enforceable yet**; a run using them is flagged incomplete |

### The operator console

Everything is server-rendered Jinja2 with vendored htmx, a vendored Chart.js, and hand-rolled CSS — no Node and no build step at runtime. One exception: the **Compare stacks** page loads PapaParse and two Chart.js plugins from jsDelivr and a world map from unpkg, so it needs internet access. The navigation is grouped. **New search** opens **Find** (the filter form, with download-as-JSON, upload-and-run, and save). **Collect** holds **Searches** (run history, live status with phase, done/total, percent bar, ETA, and a ticking elapsed clock, full-width paginated results, Stop, resume, save-filter-to-library, replay, export, clone, compare-with), **Corpora** (freeze a finished search into a named snapshot), and **Library** (saved filters you can run, rename, or delete). **Study** holds **Detections** (coding-agent detection runs), **Analysis** (per-detection reports and chart dashboards), and **Compare stacks** (upload one exported CSV per language stack and compare adoption in the browser). **Help & settings** holds the **Guide** and **System** (status, performance, limits), which links to **Settings** (run caps) and **Metrics** (SLOs); `/health` is a JSON probe. Keyboard navigation (`g` then `h`/`n`/`s`/`c`/`l`/`d`/`a`, `j`/`k`, `Enter`, `?`, `Esc`), dark mode, and CSRF-protected forms come standard; page, sort, and page size always live in the URL, so any view is linkable.

### Reproducibility

- Filter-spec v1 JSON in, run bundle out: `bundle.json`, `corpus.csv`, and persisted run metadata.
- Replay by filter hash, run-scoped export (`json`/`csv`), and run-to-run diff (`new repos / gone / changed`).
- A per-run quality report: count parity, duplicates, null ratios, incompleteness, bundle readability, field coverage.
- An audit log with one row per GitHub response (params, status, rate-limit headers, retry-after, Link, totals, token fingerprint, latency) and an SLO dashboard on top (limiter state, GraphQL points remaining, run counts, incomplete ratio, `422/403+429` rates, p95 latency, geo unmatched rate).

### Optional cloning

Fetching never clones. If you want code on disk, the Clone control takes a count (top-N by current sort) and a mode — `shallow` (`--depth 1`), `file_only` (`--depth 1 --no-checkout`), or `windowed` (`--filter=blob:none --no-checkout`) — previews the disk estimate, warns below 2 GiB free, and clones into `clones/<filter_hash>/<run_id>/<owner__repo>/`. Retries skip finished repos, progress persists, and cancelling is supported. Zero clones is a complete, valid run.

### Guardrails

Localhost binding by default, TrustedHost allowlist, Origin/CSRF middleware, and request body caps (1 MiB JSON, 10 MiB filter uploads on `/find`; the repo-list import on `/detections/new` is uncapped). Tokens live only in the environment; logs record fingerprints, not secrets; filter-spec files explicitly reject token-like fields; and startup recovers orphaned runs instead of leaving them spinning.

## How it's built

Everything runs from the repo source with `PYTHONPATH=src` (implicit namespace packages — there is no installed package or console script). The only runnable entry point is `python -m serve`, and the layout follows the pipeline:

| Path | Responsibility |
|---|---|
| `src/lib/` | GitHub client (`httpx`), token loading/fingerprinting, retry orchestration, generic GraphQL batch engine, deadlines, audit records, query tokenizing/qualifier validation |
| `src/discover/` | GraphQL search client (batched count probes, parallel page fetching), `since` cursor scan (quarantined runner), org/user enumeration, discovery pipeline (shard planning/execution, upserts, audit buffering) |
| `src/limiter/` | Redis Lua token-window buckets, the throttle classifier, secondary-limit tracking, and the opt-in adaptive concurrency controller |
| `src/scheduler/` | `created:` shard planner, shard state machine + shard store |
| `src/store/` | SQLAlchemy models, upserts/dedupe, rename history, lifecycle (tombstones), app settings |
| `src/hydrate/` | REST repo hydration (ETag, redirects, commit counts), GraphQL repo adapter, batched refresh driver |
| `src/enrich/` | Geo resolver + gazetteer, geo-validation workflow, trees-first file presence, GraphQL file/owner adapters, cost planner, segment executor, repo cloner |
| `src/detect/` | Coding-agent detection: trace-pack loader/builder (`python -m detect.packs`), API orchestrator and channel collectors, git/hybrid clone orchestrator, local repo walk, PR-metadata sidecar, structured-file predicates, AGENTS.md content attribution, four-account token pool, estimates |
| `src/serve/` | FastAPI app and middleware, run runner + background executor, filter-spec parsing/hashing, virtual params, console pages/templates/static, exports, clone registry, library, corpora, diff, quality, metrics, settings, detection pages, analysis reports/dashboards, Compare stacks, Guide |
| `migrations/` | Alembic revisions `0001`–`0027` (16 tables; later revisions add audit telemetry, adaptive/detection settings and evidence, versioned geo resolution, analysis snapshots, lifecycle trace-pack metadata, and detection checkpoints) |
| `packs/` | Frozen trace-pack JSON files and the sources they were built from |
| `scripts/` | Offline operator tools: trace-pack builders and gates, geo benchmark, run-country backfill, integrated-dataset builders, replay/equivalence verifiers |
| `tests/` | `unit/`, `integration/`, `contract/`, `golden/`, `js/` suites |
| `design/`, `findings/`, `docs/` | Research, frozen specs, plans, environment and legal runbooks (not runtime code) |

The stack, in one sentence: Python 3.12+ (PEP 695 syntax is used, so 3.12 is mandatory), FastAPI + Uvicorn, Jinja2 + vendored htmx + hand-rolled CSS, SQLAlchemy 2.x + Alembic on PostgreSQL, Redis 7 (or `fakeredis`), `httpx`, and Pydantic. Pinned versions are in [`requirements.txt`](requirements.txt) and [`requirements-dev.txt`](requirements-dev.txt).

### Rate limiting, the short version

Pacing is a first-class subsystem here, not a retry loop bolted on:

- Four Redis token buckets — `search` (30/min; retained, but the shipped paths no longer use it), `core` (5,000/hr), `code_search` (10/min), `graphql` (5,000 pts/hr; one request costs `round(connections ÷ 100)` points, minimum 1, which is why batching 29 repos at once is far cheaper than 29 requests) — keyed by resource and token fingerprint.
- Response headers are authoritative. `X-RateLimit-*` values are reconciled into the buckets, and `remaining == 0` pauses only the exhausted bucket until its reset.
- Every failure maps to exactly one action: `retry_after`, `wait_reset`, `backoff` (jittered and bounded by the run deadline), `shard` (the cap-`422`; the GraphQL planner keeps every shard under the cap, so discovery no longer provokes it), `fix` (a validation-`422`), or `fail_loud` (bad credentials). SSO partial results — a `200` that quietly withholds some orgs — degrade to per-repo fallback instead of aborting the run. No loop without a limit; no silent degradation. Credentialed requests refuse non-GitHub hosts, so a redirect can never leak a token.
- Without Redis the runner falls back to `fakeredis` with a warning (`GITCORPUS_REDIS_STRICT=1` forbids that fallback). Unit tests are hermetic via `fakeredis[lua]`.

## Data model and run artifacts

Sixteen PostgreSQL tables, across twenty-seven Alembic revisions:

| Table | Purpose |
|---|---|
| `owners` | Owner identity (login, type) plus enrichment: location raw, `country_iso`, geo confidence + resolver version, company/blog, ETag |
| `repos` | Repo metadata mirror keyed on immutable `id`: names, description, language, license, topics, flags, counts, `created/pushed/updated`, ETag, `deleted_at` |
| `full_name_history` | Rename/transfer log (`repo_id`, `full_name`, `seen_at`) |
| `geo_cache` | Normalized location + resolver version → country, confidence, hit count |
| `shards` | Discovery shard state: kind, GraphQL query, `created:` ranges, state, totals, fetched, incomplete |
| `audit_log` | One row per GitHub response: params, status, rate-limit headers, retry-after, Link, totals, token fingerprint, latency |
| `runs` | One row per search or detection: `kind` (`find`/`detect`), source run for detections, filter hash + spec, status (`queued/running/done/partial/failed/cancelled`, the last shown as "Stopped"), timestamps, counters, live progress columns (phase, done/total), result summary, error, bundle dir |
| `run_items` | Frozen per-run result snapshot (repo id, stars, repo creation date, commit count, pushed, flags, geo, virtuals, detection rollup) |
| `analysis_snapshots` | Versioned, cached analysis payload per finished detection run |
| `saved_filters` | Named saved filter specs |
| `app_settings` | Single-row run limits and toggles (editable at `/settings`, pinnable by env) |
| `corpora` | Named frozen corpora referencing their source run |
| `trace_packs` | Immutable, versioned detection patterns and agent/channel metadata |
| `detection_evidence` | Per-repo, per-agent evidence emitted by detection runs |
| `detection_repo_filters` | Compact per-run detection facets for fast agent/channel filtering |
| `detection_checkpoints` | Per-repo resume state for git and hybrid detection runs |

One run leaves these files on disk, in a directory named by its filter hash and run id:

```
runs/<filter_hash>/<run_id>/
├── bundle.json          # filter, ran_at, api_version, totals, items[], field_stats, timings
├── corpus.csv           # id,full_name,stargazers,pushed_at,archived,language,license_spdx,country_iso,geo_confidence,country
├── detections.csv       # detection runs only
└── clone-progress.json  # written only while cloning
clones/<filter_hash>/<run_id>/<owner__repo>/   # one dir per clone, with a done marker
```

`field_stats` inside the bundle records hydration statistics, per-field survivors (the filter funnel), `per_field_sources`, `calls_spent`, `requeues`, `warnings`, and GraphQL batch statistics — so every enriched field can be traced back to how it was obtained. `runs/` and `clones/` are runtime artifacts and git-ignored.

## Getting it running

### What you need

| Requirement | Notes |
|---|---|
| **Python 3.12+** | Mandatory (PEP 695 syntax). CI uses 3.12. |
| **PostgreSQL 17+** | The schema needs `citext`, `jsonb`, and arrays. `docker-compose.yml` provides 17. |
| **Redis 7** | Strongly recommended. Without it the app degrades to `fakeredis` (fine for tests, not for real pacing). |
| **GitHub token** | Required to crawl. A classic token or a fine-grained PAT with `metadata:read` over public repos is enough. Never commit it. |
| **`git` CLI** | Optional — needed for the clone feature and for `git` and `hybrid` detection runs. |
| **Node.js 18+** | Optional — only for the JS unit tests (their pytest wrappers skip without it). |
| **Docker** | Optional — only if you use the provided Compose services. |

### Quickstart (Docker Compose)

```bash
git clone https://github.com/Thabettt/gitcorpus.git
cd gitcorpus
docker compose up -d          # PostgreSQL 17 on 5432 (and 5433, via docker-compose.override.yml), Redis 7 on 6379
```

Create and activate a virtual environment:

```powershell
# Windows (PowerShell)
python -m venv .venv
.venv\Scripts\Activate.ps1
```

```bash
# macOS / Linux
python -m venv .venv
source .venv/bin/activate
```

Install the pinned dependencies:

```bash
pip install -r requirements.txt -r requirements-dev.txt
```

Set the environment (swap in your own token):

```bash
# macOS / Linux
export DATABASE_URL='postgresql+psycopg://gitcorpus:gitcorpus@localhost:5432/gitcorpus'
export REDIS_URL='redis://localhost:6379/0'
export GITHUB_TOKEN='ghp_your_token_here'
```

```powershell
# Windows (PowerShell) — session only
$env:DATABASE_URL = 'postgresql+psycopg://gitcorpus:gitcorpus@localhost:5432/gitcorpus'
$env:REDIS_URL = 'redis://localhost:6379/0'
$env:GITHUB_TOKEN = 'ghp_your_token_here'
```

Apply the migrations:

```bash
alembic upgrade head
```

Start the console:

```powershell
# Windows (PowerShell)
$env:PYTHONPATH = 'src'
python -m serve
```

```bash
# macOS / Linux
PYTHONPATH=src python -m serve
# equivalent explicit form
PYTHONPATH=src uvicorn serve.app:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000/>. The dashboard greets you, and `/health` tells you plainly whether the database, Redis, and a GitHub token are all present. You're ready to crawl.

### Manual / native services

Already run PostgreSQL and Redis, or prefer not to use Docker? Skip Compose and point the environment at your instances:

- `DATABASE_URL` — any PostgreSQL 17+ database; `alembic upgrade head` creates everything.
- `REDIS_URL` — any Redis 7 instance. If it's omitted or unreachable, the app logs a warning and falls back to `fakeredis`; set `GITCORPUS_REDIS_STRICT=1` to make an unreachable Redis a hard failure instead.

Everything else is identical to the quickstart.

### Windows local development (project-local services)

The development environment ran from a non-elevated Windows shell, so it deliberately avoids Windows services and Docker Desktop:

- A **project-local PostgreSQL cluster** (created with the same PG binaries, port `5433`, data under `%LOCALAPPDATA%\gitcorpus\pgdata`) started by `pg_ctl`, with databases `gitcorpus` and `gitcorpus_test`.
- **Redis 7 from WSL2 Ubuntu** via `wsl -u root -- service redis-server start`.
- User-level environment variables (`DATABASE_URL`, `TEST_DATABASE_URL`, `REDIS_URL`, `GITHUB_TOKEN`). One gotcha worth internalising: a process that is already running does not see newly set variables, so restart your terminal or editor after changing them.
- Per-user logon scheduled tasks (`gitcorpus-postgres`, `gitcorpus-redis`) start both services automatically.

Every command — creation, start/stop/status, password rotation, troubleshooting — is documented in [`docs/environment.md`](docs/environment.md). That document also records the deliberate deviation from Compose: `docker-compose.yml` stays in the repo for environments that do have Docker.

Two shortcuts sit on top of that setup:

- **`setup-windows.ps1`** is a one-shot, re-runnable installer. It installs Git and Python 3.12 with winget when missing, clones or fast-forwards the repo, creates `.venv`, provisions PostgreSQL 17 on port `5433` (a Docker container or a project-local cluster) and Redis 7 (Docker, WSL, or Memurai), stores the credentials as user environment variables, registers the `gitcorpus-postgres`/`gitcorpus-redis` logon tasks, applies the migrations, and starts the console. It keeps a copy at `%LOCALAPPDATA%\gitcorpus\gitcorpus.ps1` for `-Action start|stop|status`.
- **`./start`, `./shutdown`, `./restart`** (bash, for Git Bash on Windows) start the services, apply migrations, and run the server detached with its PID and logs under `%LOCALAPPDATA%\gitcorpus\`; `./shutdown` stops it by PID file or by whatever listens on the port. `start.sh` is a simpler foreground launcher for a POSIX `.venv/bin` layout that loads `.env` and expects PostgreSQL on `5433`.

### Environment variables

Everything is read from the environment only. Secrets are never stored in the repo or the database.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | — (required) | SQLAlchemy DSN, e.g. `postgresql+psycopg://user:pw@host:5432/gitcorpus`. Without it every page and run that touches the database fails, and `/health` reports `database: false`. |
| `GITHUB_TOKEN` | — (required to crawl) | Single GitHub token. Audit logs store only its SHA-256 fingerprint. |
| `GITHUB_TOKENS` | — | Comma-separated token list; takes precedence over `GITHUB_TOKEN`. Single-token API detection uses the first entry; four-account mode requires exactly four entries; hybrid detection rotates its PR-metadata calls over every configured token. Searches and hydration use the first token. On Windows, `python -m serve` fills a missing `GITHUB_TOKEN`/`GITHUB_TOKENS` from the user's registry environment, so a terminal opened before `setx` still sees new tokens. |
| `REDIS_URL` | fakeredis fallback | Redis DSN for limiter buckets and metrics. |
| `GITCORPUS_REDIS_STRICT` | unset | `1` disables the fakeredis fallback; an unreachable Redis fails loudly. |
| `GITCORPUS_HOST` / `GITCORPUS_PORT` | `127.0.0.1` / `8000` | Bind address for `python -m serve`. |
| `GITCORPUS_ALLOWED_HOSTS` | loopback only | Extra comma-separated hosts for TrustedHost (behind a proxy, set the public hostname and run uvicorn with `--proxy-headers`). |
| `GITCORPUS_REQUEST_DEADLINE_SECONDS` | `3600` | Deadline for a synchronous API/run request; pins the `/settings` field. |
| `GITCORPUS_CLONE_TIMEOUT_SECONDS` | `1800` | Per-clone timeout. |
| `GITCORPUS_MAX_SHARDS` | `10` | Shard cap per run (pins `/settings`). |
| `GITCORPUS_MAX_CANDIDATES` | `500` | Candidate cap per run. |
| `GITCORPUS_MAX_HYDRATE` | `200` | Hydration cap per run (must be ≤ candidates). |
| `GITCORPUS_MAX_ENRICH` | `100` | Enrichment-check cap per run. |
| `GITCORPUS_GRAPHQL_BATCH` | `true` | Toggle batched GraphQL (falls back to per-repo REST when off). |
| `GITCORPUS_GRAPHQL_BATCH_SIZE` | `29` | Aliases per GraphQL request (1–50); env overrides above 50 are clamped at load. |
| `GITCORPUS_ADAPTIVE` | `false` | Turns on the adaptive concurrency controller for batched hydration (pins the `/settings` toggle). |
| `GITCORPUS_MAX_CONCURRENT` | `10` | Max in-flight requests per endpoint/token (1–100; hydration uses at most 32). |
| `GITCORPUS_DISCOVERY_CONCURRENCY` | `32` | Discovery worker pool size (1–64); one GraphQL search connection per page. |
| `GITCORPUS_DETECT_CONCURRENCY` | `32` | Detection scan workers (1–64); git-source detection runs clone this many repos in parallel. Detection only — searches are unaffected. |
| `GITCORPUS_DETECT_TOKEN_MODE` | `single` | API detection credentials: `single` uses the first configured token; `pool4` requires exactly four tokens from four distinct accounts. Can also be changed under System → Limits. |
| `GITCORPUS_CLONES_ROOT` | `clones` | Clone root for detection scans. Point this at a non-synced disk (e.g. `D:\gitcrawl-clones`) so OneDrive/backup watchers do not churn the git objects. |
| `GITCORPUS_GIT_BIN` | `git` on `PATH` | Explicit path to the `git` executable used by clone detection. |
| `GITCORPUS_PR_GATE` | `32` | Max concurrent PR-refs fetches during git/hybrid detection. |
| `GITCORPUS_CATFILE_OP_TIMEOUT_SECONDS` / `GITCORPUS_CATFILE_REPO_TIMEOUT_SECONDS` | `60` / `180` | Watchdogs for one `git cat-file` batch operation and for a whole repository walk during clone detection. |
| `GITCORPUS_PHASE_METRICS` | unset | A directory; when set, git detection appends one JSON line of per-repo phase timings per scanned repo (diagnostics only). |
| `GITCORPUS_WALK_VERIFY_PCT` | `0` | Percentage of order-dependent PR windows additionally verified against `git rev-list`; off by default, capped at 2 spawns per `walk_windows` call, and exhausted-before-depth walks are never sampled. Mismatches self-heal and disable the in-process path after 3. Gates/tests set `100`. |
| `TEST_DATABASE_URL` | — | Test database; its name must end in `_test` (destructive-safe). Suites skip without it. |
| `GITCORPUS_REQUIRE_TEST_DB` | unset | `1` turns a missing test database into a failure instead of a skip (used in CI). |
| `UPDATE_GOLDEN` | unset | `1` regenerates the golden snapshots. |

The default run caps are intentionally small — laptop-friendly, interactive. Raise them at **System → Limits** (`/settings`) for corpus builds — the **Set to corpus-build limits** button applies 1,000 shards; 100,000 candidates/hydrate/enrich; a 24 h deadline; batch 29; concurrency 32; discovery workers 32; detection workers 64; adaptive off — or pin them from the environment; the settings page renders env-pinned fields as read-only.

### Database migrations

```bash
alembic upgrade head        # run from the repo root, with DATABASE_URL set
```

One warning worth reading before you point this at a large database: migrations `0005`–`0007` rewrite constraints and indexes on live tables and take write-blocking locks, and `0020`, `0022` and `0025` build indexes on `run_items` / `detection_evidence` without `CONCURRENTLY`. On a big database, run them in a maintenance window or convert them to `CONCURRENTLY` builds as described in [`docs/environment.md`](docs/environment.md#migration-locking). `0027` already builds its `detection_evidence` indexes `CONCURRENTLY` in an autocommit block. A downgrade of `0004` can also be lossy for rows with a `NULL` `repo_id`; see the migration's docstring.

Migration `0019` versions geo-resolution results and clears only the mutable derived country/confidence fields on `owners`; stored raw locations and frozen `run_items` are preserved. New country-filtered searches re-resolve those locations locally, and `scripts/backfill_run_countries.py --run-id ID --freeze-only` can refresh a stored detection run without spending GitHub requests (it drains every remaining owner by default; `--repeat` is a deprecated no-op).

## Using gitcorpus

### A first search

1. Start the app and open <http://127.0.0.1:8000/>.
2. Go to **Find** (`/find`): enter a GitHub query (e.g. `language:rust stars:>100`) and optionally virtual filters such as `has_dockerfile` or `owner_country`.
3. Run it. The run page polls live status — phase, done/total, percent bar, phase-relative ETA, and a ticking elapsed clock — with a **Stop search** button that leaves the run resumable as "Stopped". When it finishes it shows counts (found / saved / passed / unavailable / with Dockerfile), warnings, and partial-result flags.
4. Inspect the full results page, **export** JSON/CSV, **compare** against the previous same-filter run, or **freeze** the result as a corpus.
5. Optional: clone the top-N with the Clone control.

A first run on default limits will intentionally stop after a few hundred candidates and mark itself partial — that's the laptop-friendly default working as designed. Raise the caps on `/settings` for full-corpus runs.

### Filter-spec v1, the document behind every search

```json
{
  "gitcorpus_filter": 1,
  "q": "language:rust stars:>100",
  "sort": "stars",
  "order": "desc",
  "virtual": {
    "has_dockerfile": true,
    "owner_country": "DE",
    "min_commits": 100
  },
  "page": {"per_page": 100, "max_pages": 10}
}
```

- `q` — the GitHub query string; validated against the qualifier allowlist (max 256 keyword characters and 5 boolean operators; `props.*` requires exactly one `org:` scope).
- `sort` — one of `stars`, `forks`, `help-wanted-issues`, `updated`; `order` — `desc` or `asc` (ignored without `sort`).
- `virtual` — see the [virtual filter table](#virtual-filters); `owner_country` implicitly raises `min_geo_confidence` to its default tier.
- `page.per_page` — 1–100; `page.max_pages` — 1–10.
- `frame` — opaque corpus-frame config recorded verbatim (for study designs); `as_of` — an ISO-8601 date/datetime recorded with the run.
- The same document is what "Download as JSON" produces on `/find` and what "Upload and run" accepts. Files are validated before execution and may not contain tokens or local state.
- Canonical serialization of the normalized spec is hashed (SHA-256) into the `filter_hash` that identifies runs.

### JSON API

Examples assume the app is on `http://127.0.0.1:8000`.

Synchronous search with virtual filters:

```bash
curl "http://127.0.0.1:8000/vsearch/repos?q=language:rust%20stars:%3E100&has_dockerfile=true&per_page=5"
```

Run a full filter spec and get the frozen result body:

```bash
curl -X POST http://127.0.0.1:8000/vsearch/run \
  -H 'Content-Type: application/json' \
  -d '{
    "gitcorpus_filter": 1,
    "q": "language:rust stars:>100",
    "sort": "stars",
    "order": "desc",
    "virtual": {"has_dockerfile": true, "min_commits": 100},
    "page": {"per_page": 100, "max_pages": 10}
  }'
```

The response includes a `filter_hash`. Replay the latest ready run for that filter, or export it:

```bash
curl "http://127.0.0.1:8000/vsearch/runs/<filter_hash>"
curl -OJ "http://127.0.0.1:8000/vsearch/runs/<filter_hash>/export?format=csv"
curl -OJ "http://127.0.0.1:8000/runs/<run_id>/export?format=json"
```

Unknown parameters are rejected locally with a `400` and a hint — a typo like `updated:>2024` never silently becomes a text search. Invalid virtual values are rejected the same way, before any GitHub call.

### Console routes, in one table

| Path | What it does |
|---|---|
| `/` | Dashboard: health badges, quick find, recent runs |
| `/find` (`/vsearch/` alias) | Filter form: run, download as JSON, upload and run, save |
| `/runs` | Run history with status/hash filters and paging |
| `/runs/{id}` | Run detail: live phase progress + ETA, Stop, counts, warnings, save-filter-to-library, export/replay/resume/clone, compare-with |
| `/runs/{id}/results` | Full-width result table; page, sort, and page size live in the URL |
| `/runs/{id}/diff?against={baseline_id}` | Compare with an earlier run (defaults to the previous same-filter run) |
| `/corpora`, `/corpora/{id}` | Frozen corpora and their contents |
| `/detections` | Detection runs list, plus a button that deletes leftover `detect-*` clone folders |
| `/detections/new` | Start a detection from a finished search or from an imported repo list (CSV/JSON upload) |
| `/detections/from/{run_id}` | Detection options for a search — method (API, local clone, hybrid), fast mode, trace pack, agents, channels, top-N — with a live estimate; submitting starts a detect run |
| `/detections/{run_id}` | Detection detail: live progress, per-agent summary, per-repo evidence filtered server-side, exports |
| `/partials/detections/{run_id}/estimate`, `/partials/detections/{run_id}/status` | Live estimate and progress partials for the pages above |
| `/analysis`, `/analysis/{run_id}`, `/analysis/{run_id}/dashboard` | Finished detections; per-run analysis report (agent share, country, size, stars, commits, language, wealth, robustness, coverage); chart dashboard |
| `/compare` | Compare stacks: client-side comparison of uploaded per-stack CSVs |
| `/guide` | In-app guide to the console |
| `/filters` | Saved filter library (HTML for browsers, JSON for other clients) |
| `/system` | Status / Performance / Limits overview |
| `/settings` | Run limits for new runs (env-pinned fields read-only) |
| `/health` | DB/Redis/token-present booleans only |
| `/metrics`, `/api/metrics` | SLO dashboard and JSON payload |

### API routes, in another

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/vsearch/repos` | Synchronous search (`q`, `sort`, `order`, `per_page`, `page`, virtuals) |
| `POST` | `/vsearch/run` | Execute a filter spec, return the result body |
| `GET` | `/vsearch/runs/{filter_hash}` | Replay the latest ready run for a filter hash |
| `GET` | `/vsearch/runs/{filter_hash}/export` | Export by filter hash (`format=json\|csv`) |
| `GET` | `/runs/{run_id}/export` | Run-scoped export (`format=json\|csv`, plus `detections`, `detections-json`, and `comparison` — the Compare stacks CSV — for detect runs; unfinished detect runs answer `409`) |
| `GET` | `/api/runs/{run_id}/diff` | Compare a run with a baseline |
| `POST` | `/runs/{run_id}/cancel` | Stop a queued/running run (cooperative; it becomes resumable `cancelled`) |
| `POST` | `/runs/{run_id}/resume` | Resume a failed, partial, or stopped run (searches reset and re-fetch; detections keep every repo that finished cleanly and rescan the rest) |
| `POST` | `/runs/{run_id}/replay` | Re-run a search's filter as a new run |
| `POST` | `/runs/{run_id}/corpus` | Freeze a finished run as a named corpus (`POST /corpora/{id}/delete` removes one) |
| `POST` | `/runs/{run_id}/save-filter` | Save the run's filter into the library |
| `GET` | `/runs/{run_id}/quality` | Per-run quality report |
| `GET` | `/runs/{run_id}/clone-estimate` | Clone disk estimate preview |
| `POST` / `DELETE` | `/runs/{run_id}/clone` | Start / cancel cloning the top-N |
| `GET` / `POST` | `/filters` | Saved filters (HTML or JSON) / save a filter |
| `POST` | `/filters/{id}/run`, `/filters/{id}/rename`, `/filters/{id}/delete` | Run, rename, or delete a saved filter |
| `GET` | `/api/trace-packs`, `/api/trace-packs/{version}` | Frozen trace-pack summaries and full pack metadata |
| `GET` | `/api/detections/{run_id}/evidence` | Paged, filterable evidence rows for a detect run |
| `POST` | `/analysis/{run_id}/country-backfill` | Resolve missing owner countries for a detect run's analysis |
| `POST` | `/detections/flush` | Delete leftover `detect-*` clone folders not used by an active run |

### Cloning, the optional epilogue

From a finished run, `GET /runs/{id}/clone-estimate?limit=N&mode=MODE` previews disk usage, `POST /runs/{id}/clone` starts the clone, and `DELETE /runs/{id}/clone` cancels it. The three modes:

- `shallow` — `git clone --depth 1` (working tree, last commit)
- `file_only` — `--depth 1 --no-checkout` (no working tree)
- `windowed` — `--filter=blob:none --no-checkout` (history without blobs)

Clones land in `clones/<filter_hash>/<run_id>/<owner__repo>/`, and completed directories are skipped on retry.

## Testing, linting, and type checking

The suite collects **2,437 Python tests** (1,248 unit, 471 integration, 714 contract, 4 golden) plus the Node-run JS helper tests. CI runs it on Ubuntu and Windows against real PostgreSQL and Redis (service containers on Linux, native services on Windows).

```bash
pytest                                   # all suites; DB-backed suites skip without TEST_DATABASE_URL
pytest tests/unit                        # hermetic unit tests (no services needed)
pytest tests/integration tests/contract  # DB-backed (set TEST_DATABASE_URL)
pytest -q --cov=src --cov-report=term-missing   # coverage gate: fail_under = 93%
node --test tests/js/*.test.mjs          # JS helper tests (optional; pytest wrappers skip without Node)
UPDATE_GOLDEN=1 pytest tests/golden      # regenerate snapshots after intended console/API changes
```

With a test database (its name must end in `_test`):

```bash
TEST_DATABASE_URL='postgresql+psycopg://gitcorpus:gitcorpus@localhost:5432/gitcorpus_test' \
GITCORPUS_REQUIRE_TEST_DB=1 pytest
```

```powershell
$env:TEST_DATABASE_URL = 'postgresql+psycopg://gitcorpus:gitcorpus@localhost:5432/gitcorpus_test'
$env:GITCORPUS_REQUIRE_TEST_DB = '1'
pytest
```

Lint, format, and types:

```bash
ruff check src tests        # rules E, F, I, UP, B; line length 100
black --check src tests     # formatting; black src tests to fix
mypy                        # gated packages: lib, limiter, store, scheduler (ratchet policy in pyproject.toml)
```

Two pieces of test furniture deserve a sentence each. The `golden/` suite snapshots console pages and pins the OpenAPI schema hash, so any unintended API or markup change fails CI until regenerated deliberately. And the coverage gate (`fail_under = 93`) is a floor, not a target — coverage last measured around 95%.

### Validating owner-country inference

The resolver is paired with a research-validation workflow rather than an accuracy claim inferred from test coverage. `scripts/geo_benchmark.py` creates a deterministic de-identified sample, independently shuffled blinded annotation packs, disagreement-only adjudication, design- and owner-weighted estimates with conservative 95% intervals, predeclared release gates, and a SHA-256 audit package. The untouched holdout is the only split eligible for release claims; weak website/timezone assignments remain outside the default production threshold. See [`docs/geo-validation/README.md`](docs/geo-validation/README.md) and the frozen [`annotation policy`](docs/geo-validation/annotation-policy-v1.md).

## Being a good citizen

- **Localhost by default, no authentication.** The console is a single-operator tool. It binds `127.0.0.1` and enforces a TrustedHost allowlist; do not expose it to a network without putting real auth in front and setting `GITCORPUS_ALLOWED_HOSTS` plus proxy headers.
- **CSRF** protection via an Origin/Referer check and a per-request token; state-changing bodies are size-capped.
- **Tokens** are read from the environment only. They are never written to the database, never rendered in the console, and never logged raw — audit records store a SHA-256 fingerprint. Filter-spec files explicitly reject token-like fields.
- **Upstream responses stay upstream.** API errors are mapped to defined local responses (`400`/`502`/`503`) instead of leaking raw GitHub bodies.
- **API-first and ToS-aware.** The default path is the official REST/GraphQL API. HTML scraping is off by default and gated on a `robots.txt` check and legal review. Do not share tokens across accounts to evade rate limits. Deletion/privatization handling and data-retention expectations are documented in [`docs/legal-gates.md`](docs/legal-gates.md) and [`findings/05-research-gaps.md`](findings/05-research-gaps.md) §A10.
- **Attribution and trademark.** This project is not affiliated with or endorsed by GitHub. Use a descriptive `User-Agent` (already set: `gitcorpus/0.0.1`) and avoid GitHub marks or logos in any published surface.

## Where the project is today

**Built and wired** (verifiable in `src/` and in the test suite): GraphQL two-phase live discovery (batched count probes, parallel page fetching from a `discovery_concurrency` worker pool) with the 1,000-cap planner staying inside the filter's own `created:` window; immutable-id storage and lifecycle; per-bucket rate limiting with the failure classifier; REST + GraphQL hydration with bounded batch concurrency; cost-ordered virtual enrichment (`has_dockerfile`, `owner_country` + confidence, `min_commits`/`max_commits`, `min_language_bytes`/`max_language_bytes`); the operator console (find/runs/results/diff/corpora/library/system/settings/health); run controls (Stop/resume, save filter, live phase progress with ETA); filter-spec v1 with replay and hashes; bundles and CSV; quality reports; audit log; SLO metrics; and top-N cloning.

**Coding-agent detection shipped.** A finished search or corpus offers **Detect agent use** (the nav's **Detections** page lists runs): choose an immutable trace pack, then the agents and channels **that pack** supports — packs are independent and the lists change with the selected pack ([`docs/trace-packs.md`](docs/trace-packs.md)). The schema-v1 packs `2026-10-14`/`2026-10-19` (the Robbes et al. heuristic set: 62 agents) support eight channels: file, author, branch, label, bot, commit trailer, PR metadata, issue. The schema-v2 packs define 108 families. `2026-11-14` offers 86 selectable families (78 active) and eight channels (adds opt-in targeted hidden refs; has no issue rules). `2026-11-15` adds every remaining paper heuristic plus participant rules (521 rules; 91 selectable families, including 4 adjacent tools and 1 watch family that are reported separately) and supports all nine channels. `2026-12-01` is `2026-11-15` with 40 rule corrections and a rule-consistency release gate. The v2 packs carry verified legacy evidence, lifecycle validity, observed predecessor names, forge and participant roles, semantic/metric eligibility, provenance, and a separate rejection/noise ledger. Structured JSON/YAML/TOML/workflow predicates are fetched only for path-prefiltered candidates under byte and candidate caps. A shared `AGENTS.md` is attributed to one agent from its contents (`content` evidence) only when the file addresses exactly one named agent. API detection also has an optional **fast mode** that skips reading broad workflow and compose files, roughly halving REST calls on v2 packs. The per-repo evidence list is filtered **server-side across the whole run** by signal, family, channel, lifecycle, and evidence meaning. Exports unlock when the run finishes: **Export for Compare stacks** writes the per-repo CSV the Compare stacks page reads; **Export evidence** preserves family/rule/lifecycle/semantics/forge/role/provenance/current-history fields and metric eligibility alongside raw evidence; **Export repos** includes the lifecycle rollups plus language, lifetime commit count, observed history window, eligible commit denominator, total default-branch commits, history coverage, and full-history status required by the analysis charts. The same rich contract is available from `/api/detections/{run_id}/evidence`; pack metadata is exposed at `/api/trace-packs`. Depth remains windowed (by default the last 100 commits and most recent 100 PRs/issues, each adjustable from 1 to 1,000; clone depth 1 to 5,000) and is never presented as a census. Finished detections feed the **Analysis** pages, which cache a versioned snapshot per run; tier boundaries are in [`docs/detection-tiers.md`](docs/detection-tiers.md), and the implementation contract is in [`docs/lifecycle-trace-pack.md`](docs/lifecycle-trace-pack.md).

**Three selectable methods per run.** Detection runs over the GitHub API — the default, rate-limited method above — over a **local clone** (`source: "git"`), or as **hybrid** (`source: "hybrid"`). Git mode makes a lean clone (`--depth=N --filter=blob:none`), one PR-refs fetch, and matches locally, with evidence rows, rollups, and summaries landing in the same tables. It uses zero API calls (no token needed), deletes clones after scanning by default (`clone.keep: true` retains them), and records `label`/`issue` as skipped channels — about an hour and about 4 GB for the 17.7k-repo corpus. Hybrid adds a PR-metadata sidecar to the git scan: about one GraphQL point per repo, rotated over every configured token, recovers PR descriptions, PR authors, squash-merged head branches, and `label`, and dates PR evidence; only `issue` stays API-only, and repeated API failures fall back to a plain git scan. Git and hybrid runs write per-repo checkpoints, so a resumed run rescans only unfinished repos. The options page presents each method with its pros and cons and a size-based estimate — API calls/hours; clone MB/minutes for the selected top-N.

**Four-account API detection pool.** Set **System → Limits → API detection credentials** to **Four-account pool** (or `GITCORPUS_DETECT_TOKEN_MODE=pool4`) and provide exactly four owned/authorized tokens in `GITHUB_TOKENS`. API detection verifies that they resolve to four distinct accounts, creates one audited client and independent limiter identity per token, and paces repository starts against separate REST and GraphQL budgets with a 400-unit reserve. It starts at two active repositories per account, can ramp to three after clean responses, applies a pool-wide brake on secondary limits, and records per-fingerprint utilization in run telemetry. **Single token** mode uses the first available token even when more are configured. Searches and hydration remain single-token; the pool is detection-only.

**Designed but not implemented** — the console and docs label these clearly rather than pretending:

- **`min_loc`/`max_loc`**: accepted and recorded, but full-depth LOC enrichment is not wired; using them flags the run incomplete.
- **`GET /repositories?since=` bulk enumeration**: the cursor scanner and its tests exist, but the pipeline runner is quarantined (not exposed through the console or API).
- **Org/user enumeration** (`run_org_enum`): implemented and tested, not yet reachable from a route.
- **Multi-segment enrichment parallelism**: the executor supports segments, but the runner currently always uses one.
- **Mid-run checkpointing for searches and API detections**: none — resume re-fetches from the start (upserts make that safe, only slower). Git and hybrid detections do checkpoint per repo.

Intentional dead surfaces are tracked in [`tests/quarantine_manifest.txt`](tests/quarantine_manifest.txt) and enforced by tests, so unwired code cannot silently rot. Migrations `0010`–`0011` carry the run progress columns, `0012` adds `app_settings.discovery_concurrency`, and `0013` raises the batch-size cap to 50; `0014`–`0018` add audit/adaptive/detection support, `0019` versions geo resolution, `0020`–`0022` freeze analysis fields and add analysis snapshots and an evidence index, `0023` allows the `content` channel, `0024` adds the detection token mode, `0025` adds lifecycle trace-pack metadata, `0026` adds detection checkpoints, and `0027` adds the evidence facet indexes.

**Known operational constraints**: migrations `0005`–`0007` take write-blocking locks; a run occupies the single executor for its whole duration; the default caps are small; the console has no auth (see above).

## Glossary

- **Search** — one live discovery run. Shown as runs in the console; the noun for one measurement.
- **Corpus** — a named, immutable snapshot of a finished search.
- **Detection** — a run that scans a frozen search's items (a corpus) through GitHub's API, a local clone, or both (hybrid) for coding-agent config and trace signals: up to nine channels depending on the trace pack, windowed depth, per-repo evidence with run-wide server-side filters and flat evidence/repo CSV exports. See [`docs/detection-tiers.md`](docs/detection-tiers.md).
- **`ran_at`** — the UTC moment a search measured GitHub. Every bundle records it.
- **Filter spec (v1)** — the JSON document that fully describes a search: `q`, `sort`, `order`, `virtual`, `page`, optional `frame`, optional `as_of`.
- **Filter hash** — the SHA-256 of the canonical normalized spec; the identity of a search for replay and caching.
- **Virtual filter** — a condition GitHub search cannot express; some translate to legal qualifiers, others are enforced locally after hydration.
- **Hydration** — fetching one repo's full current details. Not cloning.
- **Touch** — one request spent on one repo (to save it or check it); the term comes from the efficiency doc's metering model.
- **Sharding** — splitting one broad filter into many smaller queries, usually by creation date, so each stays under the 1,000-result cap.
- **ETag / `304`** — a stored fingerprint for a repo; if nothing changed, GitHub says so for free.
- **Run bundle** — the frozen artifact of a search: filters, `ran_at`, counts, item rows, provenance, raw upstream evidence.
- **Incomplete** — the honest flag on a run that hit a budget, a cap, or an unenforceable filter. Never silently hidden.
- **Stopped (`cancelled`)** — a run you ended with the Stop button; it keeps its shards and stays resumable.
- **Geo confidence tiers** — `exact-iso`, `name`, `region`, `gazetteer-city`, `geocoder`, `weak`; the ladder behind every owner-country answer.

## Documentation map

| Document | What it contains |
|---|---|
| [`design/spec.md`](design/spec.md) | Frozen feature specification (user stories, requirements, acceptance scenarios) |
| [`design/how-the-data-flows.md`](design/how-the-data-flows.md) | The beginner-friendly narrative this README borrows its voice from |
| [`design/corpus-building-efficient-engineering.md`](design/corpus-building-efficient-engineering.md) | The meters, the math of what is findable vs. savable, the legal limits, and the batching engine |
| [`design/landscape-comparison.md`](design/landscape-comparison.md) | Honest tool-by-tool comparison and capability matrix |
| [`design/gitcorpus-vs-seart.md`](design/gitcorpus-vs-seart.md) | The closest-prior-art comparison, in depth |
| [`design/plan.md`](design/plan.md), [`design/tasks.md`](design/tasks.md) | Stack decisions and task breakdown |
| [`design/data-model.md`](design/data-model.md) | Schema rationale and indexing notes |
| [`design/loc-dilemma.md`](design/loc-dilemma.md) | How to filter by lines of code without cloning — the LOC dilemma, measured |
| [`design/adoption-window.md`](design/adoption-window.md) | When the agent-adoption study starts, and why commits (not repos) are the unit of exclusion |
| [`design/run-limits.md`](design/run-limits.md) | What the Limits page fields mean, the rate-budget math behind them, and the coherent presets |
| [`findings/00–06`](findings/00-overview.md) | Deep research on GitHub search limits, parameters, existing solutions, gaps, and the exhaustive capability matrix |
| [`docs/development-log.md`](docs/development-log.md) | What was built, when, with which rulings and verification numbers |
| [`docs/environment.md`](docs/environment.md) | Windows/local environment: services, credentials, commands, troubleshooting, console manual pass |
| [`docs/legal-gates.md`](docs/legal-gates.md) | Compliance checklist for crawling, storing, and serving |
| [`PRODUCT.md`](PRODUCT.md) | Who the console is for and the product principles behind it |
| [`docs/trace-packs.md`](docs/trace-packs.md) | Every trace pack, its families, channels, and provenance; entry point to the pack docs |
| [`docs/detection-tiers.md`](docs/detection-tiers.md), [`docs/lifecycle-trace-pack.md`](docs/lifecycle-trace-pack.md) | Detection depth tiers and the schema-v2 rule contract |
| [`docs/findings/`](docs/findings/) | Dated measurement reports and agent-fingerprint research |
| [`docs/geo-validation/README.md`](docs/geo-validation/README.md) | Blinded owner-country annotation, adjudication, statistical evaluation, release gates, and audit artifacts |
| [`docs/superpowers/`](docs/superpowers/) | Design specs, implementation plans, and execution reports for the hardening phases |

## License

No license has been chosen for this project yet. Until one is added, the code is "all rights reserved" by default: you may view it, but you may not redistribute or reuse it without permission. If you intend to reuse any of this work, open an issue to discuss licensing.
