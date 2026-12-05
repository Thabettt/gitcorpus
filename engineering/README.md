# gitcorpus — The Engineering Explosion View

This folder takes the whole system apart, piece by piece, and writes down every engineering decision that holds it together: what each piece does, the exact constant it uses, why that constant and not another, what failed before it, and which test, measurement or incident pins it. It is not an API spec and not a user guide — it is the exploded diagram you want before changing anything.

**How it was written.** Every claim was first checked against the source at commit `ef87a28` (2026-12-03) and, where numbers describe a real run, against the live PostgreSQL database (`runs`, `run_items`, `detection_evidence`, `detection_repo_filters`, `detection_checkpoints`, `analysis_snapshots`, `audit_log`, `trace_packs`, `app_settings`, `corpora`) and the run bundles on disk. Test counts were re-collected with pytest, and CI status read from the GitHub Actions history. Where the markdown docs and the code disagree, the code wins and the disagreement is called out. Code references are `src/`-relative `file:line` unless another root is given. Defects found while tracing are collected in [15](15-known-defects.md); several were not documented anywhere before.

**Revised 2026-12-06 against `dc2804e`** (`main` after PR #6, PR #7 and R-3). Every `file:line` reference was mapped from the code it was written against to `dc2804e` (46 renumbered, two rewritten where a fix replaced the code), every backticked name and path was checked to still exist, and statuses, test counts and CI state were brought up to date.

## The running example

Every file follows one real measurement:

- **Corpus — run #87**: a frozen 17,757-repository Rust corpus, imported from `repos_rust.csv` on 2026-10-16 — the population of live search run #9 (`created:>=2025-02-24 language:rust`, `min_stars 4`, `min_commits 50`, `min_language_bytes 175000`) minus 38 repos of index drift ([05](05-corpora-and-imports.md)).
- **Detection — run #166**: API method, pack `2026-11-15`, eight channels, `scan_mode: "fast"`, windows 100/100/100, four-account token pool; 2026-11-15 15:38:35 → 21:18:42 (5 h 40 m) against a 6.17 h estimate. It wrote 17,757 run items, 756,215 evidence rows, 38,628 facets and one analysis snapshot; found a currently-present agent family in 12,974 repos (73.1%) — under the narrow headline decided on 2026-12-05 that is 12,704 (71.5%) configured or used and 10,033 (56.5%) with evidence of use ([07 §7.8](07-api-detection.md), [14 §14.9](14-decision-ledger.md)); spent 101,189 API responses and 126,799 GraphQL points with **zero** secondary-limit hits; and ended `partial` because 219 repos were unavailable (179 gone, 20 stale-branch file 404s, 20 crashed scans) and 28 `AGENTS.md` files exceeded the content cap ([13](13-run-166-walkthrough.md)).

The git runs on the same corpus (#99, #101) supply the numbers where git and hybrid detection differ ([08](08-git-hybrid-detection.md)).

## Reading paths

- **New to the project:** [00](00-orientation.md) → [13](13-run-166-walkthrough.md) → [14](14-decision-ledger.md).
- **Changing detection:** [06](06-trace-packs.md) → [07](07-api-detection.md) or [08](08-git-hybrid-detection.md) → [09](09-detection-persistence-and-exports.md) → [15](15-known-defects.md).
- **Changing the crawler:** [02](02-github-transport.md) → [03](03-find-pipeline.md) → [04](04-geo-resolution.md).
- **Interpreting results:** [10](10-analysis.md) → [06 §6.10–6.11](06-trace-packs.md) → [15](15-known-defects.md).
- **Looking up a number:** [16](16-constants-index.md).

## Files

| # | File | What it explodes |
|---|---|---|
| 00 | [Orientation](00-orientation.md) | the system in one sentence, the live-only principle, the five product principles as constraints, repository topology, stack, data flow at a glance |
| 01 | [Runtime substrate](01-runtime-substrate.md) | process start, Windows job object, orphan recovery, app factory and middleware, the single-thread executor and run lifecycle, bounded page reads, the 16 tables, migrations 0001–0027, settings precedence |
| 02 | [GitHub transport](02-github-transport.md) | meters, the client and retry loop, classifier, Redis Lua limiter, secondary tracking, audit trail, the GraphQL batch engine, the adaptive controller (off), deadlines, the wall era of 403 storms |
| 03 | [Find pipeline](03-find-pipeline.md) | filter-spec v1, qualifier validation, virtual filters, GraphQL count/plan/fetch with `created:` bisection, hydration with fetch/apply overlap, storage discipline, cost-ordered enrichment, warnings-as-partial, run #9 |
| 04 | [Geo resolution](04-geo-resolution.md) | the confidence ladder, the agreement algorithm, versioned caching, countries in detections, the blinded validation workflow and release gates |
| 05 | [Corpora and imports](05-corpora-and-imports.md) | lineage from run #9 to #166, the repo-list import (and what it drops), placeholder ids, what a detection inherits, corpora |
| 06 | [Trace packs](06-trace-packs.md) | pack invariants, the five packs, v1 flat matching, the v2 lifecycle model, rule → evidence flags, per-channel match semantics, structured predicates, the `AGENTS.md` classifier, pack `2026-11-15` in numbers, its builder bugs and the `2026-12-01` fix, precision status |
| 07 | [API detection](07-api-detection.md) | the detect spec, the runner, the four-account token pool, the orchestration loop, identity retry, every channel's queries, the per-repo document, the summary, the estimate, the API run history |
| 08 | [Git and hybrid detection](08-git-hybrid-detection.md) | the route decision, method capabilities, lean clones and git hardening, the PR-refs transport saga, in-process rev-list, the process fleet with admission/gate/breaker, checkpoints, the hybrid sidecar, runs #93/#99/#101 |
| 09 | [Persistence and exports](09-detection-persistence-and-exports.md) | per-repo transactions, indexing an append-only table, the detail page, the bundle, every export format and schema, the evidence API, the start-detection contract |
| 10 | [Analysis](10-analysis.md) | populations, the 13 headline measures, the 6 diagnostics, the snapshot cache, run #166's findings, Compare stacks |
| 11 | [Console](11-console.md) | stack, information architecture, no-auth security posture, health and polling, the run page, other pages, page performance rules |
| 12 | [Quality gates](12-quality-gates.md) | suites, database safety, structural gates, golden snapshots and the OpenAPI pin, lint/types/coverage, CI (green since PR #5), research gates, process |
| 13 | [Run #166 walkthrough](13-run-166-walkthrough.md) | the reference run from submit to analysis, with audit-log telemetry |
| 14 | [Decision ledger](14-decision-ledger.md) | every major decision: chosen, rejected, why, evidence, link |
| 15 | [Known defects](15-known-defects.md) | defects in detection, runtime, the labelling tool, exports and CI, plus open research questions, each with location, evidence, fix and status |
| 16 | [Constants index](16-constants-index.md) | every tunable number with `file:line`, and every environment variable |

## Conventions

- Run numbers (`#166`) are `runs.id`. "Detection #N" in older docs is a per-kind counter shown in the console (detection #29 = run #101; detection #3 ran over search #41).
- Times are local (+02:00 in November, +03:00 in October) unless marked UTC.
- "Rows" means `detection_evidence` rows; summary `agents`/`channels` values are scored hit counts, not repo counts ([07 §7.8](07-api-detection.md)).
- Older design docs carry a dated "Status check (2026-12-03)" banner; this bundle describes the code as it is, and cites those docs for history and measurements.
