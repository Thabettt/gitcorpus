# 00 — Orientation

[← index](README.md) · [01 Runtime substrate →](01-runtime-substrate.md)

## 0.1 The one-sentence system

gitcorpus is a single-operator, localhost research instrument that (1) takes a *live measurement* of GitHub — a validated search, sharded past the 1,000-result wall, hydrated, filtered by things GitHub cannot filter, geo-resolved, and frozen into a replayable bundle — and (2) runs *coding-agent detection* over a frozen measurement, producing per-repo, per-rule, lifecycle-labelled evidence that feeds analysis reports.

The product model in four nouns (`PRODUCT.md`, "Operating Context"):

```
Search ──freeze──▶ Corpus ──scan──▶ Detection ──read──▶ Analysis / Compare stacks
(kind=find run)   (corpora row     (kind=detect run    (analysis_snapshots,
                   → source run)    → source_run_id)     compare.js in browser)
```

## 0.2 The principle everything bends around: live-only

The README states it at line 40 and the frozen spec (`design/spec.md`, "Frozen v2") enforces it: a run measures GitHub as it is at `ran_at`. There are no background pollers, no stale indexes, no watermarks, no tails, nothing to keep alive between measurements. Decisions that follow directly from it:

| Decision | Consequence you can see in the code |
|---|---|
| No background crawl | One in-process `RunExecutor` thread (`serve/executor.py:695`); nothing runs when no run is queued. `hydrate/tail.py` is a *within-run* refresh driver, not a poller (ruling R2). |
| Lifecycle resolves inside the run | 301 renames are followed and 404s become tombstones during hydration (`hydrate/repo_client.py`, `store/lifecycle.py`), never by a later sweep. |
| The `shards.watermark` and `shards.tier` columns exist but are inert | Schema carried from the original v1 design; `scheduler/tiering.py` is 18 lines and the tiered scheduler was deleted under ruling R58. |
| Detection never searches | A detect run only visits `run_items` of a finished search (`design/detection-pipeline.md` §"Frozen corpus"). |
| Air-gap / mirror detection rejected as an "optimization" | `docs/findings/2026-10-21-detection-optimization-plan-highlights.md` item 3: it "contradicts the product". |

## 0.3 The five product principles, as engineering constraints

From `PRODUCT.md`:

1. **Live measurement, frozen evidence** → every bundle carries `ran_at`, the spec, the counts and a snapshot of every item. (The README also promises "the raw upstream JSON per repo", and `PRODUCT.md` "raw upstream responses"; `executor._bundle_item` would write `item.raw`, but no code path ever sets it, so bundles hold snapshots only — [15](15-known-defects.md) X-3.)
2. **Honest about limits** → approximate/incomplete/unavailable/unenforceable states are first-class: `RunPayload.incomplete`, `warnings`, `partial_channels`, `repos_unavailable`, tombstones, `~` before estimates.
3. **Cheap screens first, survivors only** → cost-ordered virtual enrichment ([03](03-find-pipeline.md)), cost-ordered detection channels ([07](07-api-detection.md)).
4. **Plain words over pipeline jargon** → operator copy never shows internal status names (`design/console-ux-redesign.md` §3.1); `cancelled` renders as "Stopped".
5. **Reproducible by file** → filter-spec v1 in, bundle out; `filter_hash` = SHA-256 of canonical JSON.

## 0.4 Repository topology

Everything runs from source with `PYTHONPATH=src` — implicit namespace packages, no installed package, no console script (ruling R6: "Pinned `requirements*.txt` + `pyproject.toml` tool config (no installable package)"). The only entry point is `python -m serve`.

```
src/
  lib/        GitHub HTTP client, token handling, retry, GraphQL batch engine, audit,
              qualifier validator, deadlines, cancellation/progress contextvars, procguard
  limiter/    Redis Lua token-window buckets, throttle classifier, secondary-limit tracker,
              adaptive (AIMD-style) concurrency controller
  scheduler/  created:-window shard planner, shard state machine + store, (inert) tiering
  discover/   GraphQL search (batched counts + parallel pages), discovery pipeline,
              since-cursor scan (quarantined), org/user enumeration (unrouted)
  hydrate/    REST repo client (ETag/301/404), GraphQL repo adapter, batched refresh driver
  enrich/     geo resolver + gazetteer, geo-validation workflow, trees-first file presence,
              GraphQL file/owner adapters, cost planner, segment executor, cloner
  store/      SQLAlchemy models, upserts, lifecycle (tombstones/renames), settings, bounded engine
  detect/     trace packs, API orchestrator + channels, structured predicates, content
              attribution, attribution/lifecycle, token pool, breaker, estimate,
              git orchestrator, gitio, repo_walk, local channels, PR sidecar, gitlab, forge,
              .gitignore line parsing
  serve/      FastAPI app, middleware, executor, runner, filter-spec, virtual params, pages,
              runs/exports, detect routes, analysis (+dataset/dashboard/diagnostics/
              explanations/adoption metrics), corpora, library, diff, quality, metrics,
              settings, system, guide, compare, templates, static
migrations/   Alembic 0001–0027 (16 tables)
packs/        Frozen trace-pack JSON (2026-10-14, -10-19, -11-14, -11-15, -12-01) + sources
scripts/      Offline operator tools (pack builders/gates, geo benchmark, backfills,
              integrated-dataset builders, replay/equivalence verifiers)
tests/        unit / integration / contract / golden / js
design/ findings/ docs/   research, frozen specs, plans, findings, runbooks (not runtime)
```

Size at `dc2804e` (2026-12-05): 36,539 lines of Python under `src/` across 87 tracked `.py` files (`ef87a28`: 36,052 across 86; PR #6 added `detect/gitignore.py`); the largest are `enrich/geo_resolver.py` (1,868), `enrich/geo_validation.py` (1,581), `serve/detect.py` (1,480), `serve/pages.py` (1,441), `detect/channels.py` (1,426), `serve/analysis.py` (1,388), `detect/attribution.py` (1,371).

**Layering rule (enforced).** `tests/unit/test_import_boundaries.py` makes the core packages (`lib`, `limiter`, `scheduler`, `discover`, `hydrate`, `enrich`, `store`) never import `serve` at runtime (imports under `if TYPE_CHECKING:` are exempt — the test walks the AST and skips them); a second test forbids `store` from importing `hydrate` at runtime, breaking the old `store`↔`hydrate` cycle. The rule is why the audit record lives in `src/lib/audit.py` (it was `src/serve/audit.py` until the Phase-1b hardening moved it): core code must emit telemetry without depending on the web layer. `detect` is deliberately *not* on the core list: both orchestrators import `RunPayload`/`RunPayloadItem` from `serve.executor` (`detect/orchestrator.py:39`, `detect/git_orchestrator.py:77`), because a detection's output *is* a run payload.

## 0.5 The stack and why each piece

| Piece | Choice | Why (source) |
|---|---|---|
| Language | Python 3.12+, mandatory | PEP 695 generics are used (e.g. `def chunked[T](...)` in `lib/batching.py:6`), so 3.11 cannot even parse the tree. |
| Web | FastAPI + Uvicorn | Sync route functions run in Starlette's threadpool; async routes are used only where the body is read (`await request.json()`/`form()`). |
| HTML | Jinja2 + vendored htmx + vendored Chart.js + hand-rolled CSS | "No Node, no CDN, no build step at runtime" (`PRODUCT.md`). Ruling R31 preferred Tailwind standalone output with hand-rolled CSS as fallback; R46 took the fallback and recorded htmx's sha256. The one exception is Compare stacks, which loads PapaParse + two Chart.js plugins from jsDelivr and a world map from unpkg. |
| DB | PostgreSQL 17+ via SQLAlchemy 2.x + Alembic, `psycopg` 3 | `citext` (case-insensitive `full_name`/`login`), `jsonb` (specs, evidence, summaries), arrays (topics). Dev runs PG 18.1 (ruling R4). |
| Rate state | Redis 7 (or `fakeredis[lua]`) | The limiter is Lua scripts over Redis keys; unit tests are hermetic via fakeredis with Lua. |
| HTTP | `httpx` | One `Client` per run/deps; explicit timeouts; host allowlist for credentials. |
| Validation | hand-written parsers (filter spec, detect spec, settings form); Pydantic only for the typed JSON API responses (`serve/detect.py` evidence and trace-pack models) | Bespoke parsers collect every error at once and attach an operator hint to each. |

## 0.6 The data-flow at a glance

```
FIND (kind=find)
filter-spec v1 ─▶ parse/validate (qualify.py allowlist, virtual_params) ─▶ filter_hash
   ─▶ plan_shards (GraphQL repositoryCount probes, ≤20 windows/query, bisect created:)
   ─▶ fetch shards (ThreadPool discovery_concurrency=32, 1 search connection/page of 100)
   ─▶ upsert lean rows by immutable id ─▶ hydrate (GraphQL aliases ×29, REST fallback per repo)
   ─▶ virtual filters, cost-ordered: record (stars, topic) → owner geo (stored, then fetched)
      → commits / language bytes (from hydration) → Dockerfile (file-presence batch, tree fallback)
   ─▶ run_items snapshot + bundle.json + corpus.csv  (executor.execute_run)

DETECT (kind=detect)
detect-spec ─▶ source run's run_items (scan order) ─▶ trace pack (frozen JSON in trace_packs)
   ├─ api:    per repo, cost-ordered channels over REST/GraphQL, four-account token pool
   ├─ git:    clone_lean(--depth=N --filter=blob:none --no-checkout) + PR-refs fetch,
   │          local channels via cat-file/rev-list/repo_walk; no API calls
   └─ hybrid: git + one GraphQL PR-metadata sidecar per repo (≈1 point)
   ─▶ attribution (family/rule/lifecycle/semantics/eligibility) ─▶ evidence + facets
   ─▶ per-repo rollup (run_items.detection) ─▶ result_summary ─▶ bundle + detections.csv
   ─▶ refresh_analysis_snapshot ─▶ /analysis pages
```

