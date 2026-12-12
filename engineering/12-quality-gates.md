# 12 — Quality gates: tests, CI, golden snapshots, quarantine, research gates

[← index](README.md) · [← 11 Console](11-console.md) · [13 Run #166 walkthrough →](13-run-166-walkthrough.md)

The test suite is part of the architecture: several design rules (layering, no dead code, no destructive tests against a real database, a frozen API surface) exist *only* as tests. This file lists every gate and what it protects.

Code: `tests/` (`unit/`, `integration/`, `contract/`, `golden/`, `js/`), `tests/conftest.py`, `pyproject.toml`, `.github/workflows/ci.yml`, `requirements*.txt`, `scripts/verify_walk_equivalence.py`, `scripts/verify_detection_replay.py`, `scripts/check_trace_pack.py`, `scripts/trace_pack_validation_sample.py`, `scripts/geo_benchmark.py`. Docs: `docs/superpowers/specs/2026-10-01-quality-hardening-design.md` and its five phase plans, `docs/development-log.md`.

---

## 12.1 The suites

| Suite | What it needs | What it covers |
|---|---|---|
| `unit/` | nothing (hermetic; `fakeredis[lua]`) | pure logic: classifier, buckets, adaptive, batch engine, planners, packs, attribution, channels with fake clients, gitio/repo_walk with fake repos, estimate, token pool, spec parsers, settings, metrics, quality, geo resolver, JS-helper wrappers, import boundaries |
| `integration/` | `TEST_DATABASE_URL` | upserts, lifecycle, migrations, executor, runner, hydration batches, geo resolver with the DB cache, analysis snapshot/diagnostics data, audit, library, diff, bounded engine |
| `contract/` | `TEST_DATABASE_URL` | HTTP routes through `TestClient`: pages, forms, CSRF, adversarial inputs, exports (row counts, BOM, single-line CSV, filenames, 409s), detect routes, analysis pages, settings, resume/cancel |
| `golden/` | `TEST_DATABASE_URL` | byte-exact JSON and normalised HTML snapshots of every GET route + the OpenAPI pin |
| `js/` | Node 18+ (pytest wrappers skip without it) | `applib`, `errors`, `modalfocus`, `recentfilters`, `rownav` |

**2,649 collected Python tests** at `dc2804e` (1,452 unit, 473 integration, 720 contract, 4 golden), re-counted with `pytest --collect-only` on 2026-12-05; 2,172 `test_` functions before parametrisation. The dev log records the growth: 350 (2026-10-01) → 1,020 (console build) → 1,140 (triage) → 1,435 → 1,514 → 1,633 (detection) → 1,701 (git) → 1,892 (exports) → 2,437 (2026-12-03, `ef87a28`) → 2,606 and then 2,638 (PR #6) → 2,647 (PR #7) → 2,649 (R-3). Count with `pytest --collect-only`, not from saved terminal output, which drops lines.

## 12.2 Database safety

- **The test database name must end in `_test`** (`assert_test_database`), checked before any connection — truncating fixtures cannot be pointed at the real `gitcorpus` database (ruling R13 "destructive-safe").
- DB suites **skip** without `TEST_DATABASE_URL` — unless `GITCORPUS_REQUIRE_TEST_DB=1`, which turns the skip into a failure. CI sets it, and both CI jobs include a step that *proves* a missing URL fails: it runs one contract test with `TEST_DATABASE_URL=""` and errors if pytest exits 0 ("pytest skipped instead of failing without TEST_DATABASE_URL"). A green CI can therefore never be a silently-skipped CI.
- **One cleaning path**: every DB fixture calls the `clean_db` factory (TRUNCATE of the full table list, `FULL_TRUNCATE_TABLES`); `tests/unit/test_fixture_centralization.py` rejects raw `TRUNCATE TABLE` anywhere else except three allowlisted single-purpose fixtures.
- Migrations are exercised for real (`alembic upgrade head` in fixtures; `test_models_migrations.py` checks the model set against the migrated schema).

## 12.3 Structural gates (rules that exist as tests)

| Test | Rule |
|---|---|
| `test_import_boundaries.py` | core packages (`discover, enrich, hydrate, scheduler, limiter, store, lib`) never import `serve` at runtime (AST walk, `TYPE_CHECKING` exempt); `store` never imports `hydrate` |
| `test_quarantine_manifest.py` + `tests/quarantine_manifest.txt` | every intentionally unwired symbol is listed (today: `discover.pipeline.run_since_scan`, `store.lifecycle.purge_tombstones`, `store.upserts.bootstrap_copy`) and keeps at least one test; a `src` module that loses test coverage fails |
| `test_cwd_independence.py` | representative tests run from a foreign working directory; relative `Path("…")` literals in tests are rejected (`conftest.repo_root` anchors assets) |
| `test_fixture_centralization.py` | see 12.2 |
| `test_app_singletons.py` | the lazy loader constructs each singleton once under concurrency |
| `test_pack_hygiene.py` | v2 positive regexes compile and ids are unique; catalogue counts and the pseudo family are exact; "unsafe identity hypotheses are rejections, not positive rules"; the v1 pack keeps 79 authors and a stable round-trip digest |
| `test_trace_pack_gate.py` | every frozen v2 pack passes `check_trace_pack` (baseline mapping resolves, previous rule ids survive, provenance cohort/validation declared; consistency checks from `2026-12-01`) |
| `test_trace_pack_2026_11_14/15/12_01.py` | kept sources rebuild their artifacts byte for byte; per-pack facts (roster sizes, channel sets, corrections) |
| `test_database_guard.py` | the missing-test-DB failure mode |

## 12.4 Golden snapshots and the OpenAPI pin

- `tests/golden/` drives `create_app` with injected fakes (fixed clock, `metrics_redis=lambda: None`, fixed `clone_disk_free`, seeded runs `RUN_A = 931`, `RUN_B = 932`, filter hash `c0ffee00×8`) and snapshots **55 files** under `snapshots/`: every GET route (pages, partials, exports, APIs, static CSS/JS). JSON is compared byte-exact; HTML is normalised for CSRF tokens (meta and hidden input), relative times ("3m ago"), and disk warnings. Captured headers include `content-type`, `cache-control`, `content-disposition`, `x-gitcorpus-regenerated`, `location`.
- `openapi.sha256` pins the canonical `app.openapi()` (current `028d5502…9049b73`). Any route or schema change fails CI until re-pinned deliberately; the dev log records every re-pin with old → new hash (ruling P1: every new GET route gets golden coverage and a re-pin).
- Regenerate with `UPDATE_GOLDEN=1 pytest tests/golden`.

## 12.5 Lint, format, types, coverage

- `ruff check src tests` — rules `E, F, I, UP, B`, line length 100; `black --check` line length 100, target py312.
- `mypy` gates `src/lib`, `src/limiter`, `src/store`, `src/scheduler` with `disallow_untyped_defs` for `limiter.buckets` and `limiter.classifier`. **Ratchet policy** (in `pyproject.toml`): expand one package at a time only when green; "never add a bare `# type: ignore`; overrides only tighten"; next: `discover, hydrate, enrich, serve`; end state deletes `follow_imports = "silent"`.
- Coverage `fail_under = 93`: "a floor, not a target" (93.61% locally at `dc2804e`; CI measured 91% while it was red, [15](15-known-defects.md) T-2); ratchet: raise by 1 whenever a phase's measured total exceeds the floor by ≥ 2 points, never lower it. Measured 93.41% at baseline (2026-10-02), then between 94.16% and 95.79% in every later dev-log entry up to 2026-10-18; after the red period, 93.64% (PR #6), 93.60% and 93.61% (`dc2804e`).

## 12.6 CI (`.github/workflows/ci.yml`)

On pushes to `main` and on pull requests, `concurrency: ci-<ref>` with cancel-in-progress:
- **tests-linux** (ubuntu-latest): service containers `postgres:17` (db `gitcorpus_test`) and `redis:7` with health checks; install pinned deps; ruff; black; the missing-DB proof; `pytest -q -rs --cov=src --cov-report=term-missing`.
- **tests-windows** (windows-latest): native PostgreSQL 17 service (role and DB created with `psql`), **Memurai 4.1.8** as the Redis-7-compatible server (installed from the Chocolatey package, MSI quiet install), then the same steps. The Windows job is not a formality: `tests/unit/test_procguard.py` is `skipif(os.name != "nt")`, so the job-object containment ([01 §1.1](01-runtime-substrate.md)) is only tested there. Every reference run in this bundle was also made on Windows. No doc records why the second job was added, so read that as context, not a recorded decision.
- **audit**: `pip-audit -r requirements.txt`, advisory (`continue-on-error`) "until first green run".

**Status on 2026-12-05: green.** The workflow was red from 2026-11-09 to 2026-12-03 (16 failed runs; at `ef87a28`, 11 failing tests and 91% coverage; details in [15](15-known-defects.md) T-1 and T-2). The fixes landed in `4d5453b`, `62d2f09` and `918a789` and were merged as PR #5; the merge run on `main` (47255311405, 2026-12-04) passed in 24 min 28 s. About 17 of those minutes were one test waiting on token-pool pacing (T-3); with the fixture fixed on branch `fix/measurement-and-labelling` (PR #6) the full suite collects and passes 2,606 tests, 0 failed, coverage 93.64% on the development machine (an earlier note said 2,534: the count was read from saved terminal output, which drops lines; `pytest --collect-only` gives 2,606, and CI ran 2,607; with the later two-bound and `.gitignore` changes on the same branch, 2,638 pass, coverage 93.60%), and CI on PR #6 (run 47472948391, commit `d51b5e5`) passed: tests-linux in 2 min 57 s, tests-windows in 6 min 3 s, audit in 35 s. PR #6 was merged into `main` on 2026-12-05 as `afd01f3`; that merge run on `main` (47530956213) passed, tests-linux in 3 min 21 s, tests-windows in 7 min 51 s, audit in 31 s, against 24 min 28 s for the PR #5 merge run.

**Later on 2026-12-05.** PR #7 (D-21, L-8) passed on its branch (tests-linux 3 min 1 s, tests-windows 8 min 6 s, audit 30 s) and was merged as `174af16`; its run on `main` was cancelled by the next push (`concurrency: cancel-in-progress`), and the following docs commit `5bf5808` passed. A run on the earlier docs-only commit `c8b601d` (47549712215) had failed on Linux in `test_planner_targets_created_windows_from_the_page_budget` with a `UniqueViolation` on `owners_login_key`: a real race between parallel discovery shards, not a flaky test ([15](15-known-defects.md) R-3). Its fix, `dc2804e`, passed on `main` (run 47573451622: tests-linux 3 min 24 s, tests-windows 8 min 7 s, audit 37 s), with 2,649 tests passing locally.

Pinned runtime deps: `fastapi 0.142.2, jinja2 3.1.6, uvicorn 0.41.0, python-multipart 0.0.32, httpx 0.28.1, sqlalchemy 2.1.1, alembic 1.20.0, psycopg[binary] 3.3.6, redis 8.1.0, pydantic 2.13.5, pyyaml 6.0.3, geonamescache 3.0.2`; dev: `pytest 9.1.1, black 26.5.1, ruff 0.16.9, fakeredis[lua] 2.38.0, pytest-cov 7.1.0, pip-audit 2.10.1, mypy 2.3.1`.

## 12.7 Research gates (correctness that tests can't prove)

| Gate | Script | Contract |
|---|---|---|
| Walk equivalence | `scripts/verify_walk_equivalence.py` | the in-process walker vs `git rev-list -n <depth>` over real repos: **100% set equality** required (4,689 tips / 52 repos / 0 mismatches) ([08 §8.5](08-git-hybrid-detection.md)) |
| Detection replay | `scripts/verify_detection_replay.py` | re-scan repos covered by a preserved run; byte-identical evidence rows and documents modulo timestamps; divergences must be proven drift ([08 §8.10](08-git-hybrid-detection.md)) |
| Trace-pack release gate | `scripts/check_trace_pack.py` | static mapping/provenance checks, consistency checks, and `--run N` replay of stored file/branch evidence without API calls ([06 §6.10](06-trace-packs.md)) |
| Rule precision | `scripts/trace_pack_validation_sample.py` | 60-row strata split single-source/corroborated, AI labeller plus a blind human audit (kappa, AC1), Wilson lower bound ≥ 0.90 on the single-source hits for `strong` ([06 §6.11](06-trace-packs.md)) |
| Geo precision | `scripts/geo_benchmark.py` | blinded double annotation, holdout-only evaluation, predeclared release gates ([04 §4.5](04-geo-resolution.md)) |
| Live API facts | `tests/integration/test_golden_org.py`, the delta probe | live golden-org parity across paths (A = 566 / B = 566, empty symmetric difference) and the filter-narrows probe |

## 12.8 How work was done (process as architecture)

Development ran as **subagent-driven development** with frozen specs and reviewable batches: a fresh implementer per task, scripted briefs, spec-compliance + code-quality review after every batch, scoped re-review per fix round, a whole-branch review at the end, and a durable development log of rulings (R1–R58, P1–P16) with "cost if wrong" for each. Plans and specs under `docs/superpowers/` were written test-first ("TDD. Every behavior change gets a failing test first"), and most carry a dated "Status check (2026-12-03)" banner so stale plans are never mistaken for current behaviour. `.specify/` holds the spec-kit scaffolding used for the original frozen spec (`design/spec.md`, `plan.md`, `tasks.md` T001–T059).
