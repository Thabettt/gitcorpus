# 11 — The console

[← index](README.md) · [← 10 Analysis](10-analysis.md) · [12 Quality gates →](12-quality-gates.md)

The console is a server-rendered, single-operator web UI on `127.0.0.1:8000`. Its design constraints are product decisions recorded in `PRODUCT.md` and `design/console-ux-redesign.md`: plain words, every action states its cost, every number explains itself, read paths work without JavaScript, and no build step.

Code: `serve/pages.py`, `serve/detect.py`, `serve/analysis.py`, `serve/corpora.py`, `serve/library.py`, `serve/system.py`, `serve/settings.py`, `serve/metrics.py`, `serve/guide.py`, `serve/forms.py`, `serve/diff.py`, `serve/quality.py`, `serve/templates/*`, `serve/static/*`. Docs: `PRODUCT.md`, `design/console-spec.md`, `design/console-plan.md`, `design/console-ux-redesign.md`, `docs/superpowers/plans/2026-10-02-console-ux-redesign.md`, `…-console-settings.md`, `…-ux-polish.md`, `…-frontend-efficiency.md`, `…-slo-dashboard.md`.

---

## 11.1 Stack decisions

| Decision | Detail |
|---|---|
| Server-rendered Jinja2 | One `Jinja2Templates` instance (`pages._templates`) shared by every module; error pages too ([01 §1.5](01-runtime-substrate.md)) |
| htmx, vendored | `static/htmx.min.js` committed with its sha256 recorded (ruling R46); partial routes under `/partials/…` return HTML fragments |
| Chart.js, vendored | `static/chart.umd.min.js` v4.5.1 (+ `chart.LICENSE.md`) for the analysis dashboard |
| Hand-rolled CSS | `static/app.css` (4,349 lines); ruling R31 preferred Tailwind standalone output, R46 took the hand-rolled fallback. The current header: "gitcorpus — evidence ledger … Bone paper ground, iron-black ink, archival navy actions, vermilion reserved for provenance/incomplete." Tokens on `:root`, light and dark themes |
| Plain JS helpers, tested | `applib.js` (row cache, clone-start guard, clone-limit parsing, editable-target detection, toast messages), `rownav.js` (j/k row navigation), `modalfocus.js` (dialog focus trap), `recentfilters.js`, `errors.js`; each has a `tests/js/*.test.mjs` Node test and a pytest wrapper that skips without Node |
| Static caching | `CachedStaticFiles` sets `Cache-Control: no-cache` — always revalidate, so a redeploy never serves stale JS against new markup |
| One exception to "no CDN" | Compare stacks: PapaParse, its own Chart.js 4.4.3 and two Chart.js plugins from jsDelivr, and a world map from unpkg ([10 §10.7](10-analysis.md); `PRODUCT.md` omits the Chart.js copy) |

## 11.2 Information architecture

Navigation (`design/console-ux-redesign.md`, implemented 2026-10-03): **New search** button → `/find`; **Collect**: Searches (`/runs`), Corpora (`/corpora`), Library (`/filters`); **Study**: Detections (`/detections`), Analysis (`/analysis`), Compare stacks (`/compare`); **Help & settings**: Guide (`/guide`), System (`/system`) → Settings (`/settings`), Metrics (`/metrics`); a header status dot linking to System. Operator copy never shows internal names: `cancelled` renders "Stopped", the `writing` phase "Saving results", progress phases "Finding repos / Fetching details / Saving details / Applying filters / Saving results".

Keyboard (`base.html` + `app.js`): `g` then `h` (home), `n` or `f` (find), `s` or `r` (searches), `c` (corpora), `l` (library), `d` (detections), `a` (analysis) — `f`/`r` are undocumented aliases in `app.js`, `j`/`k` rows, `Enter` open, `?` shortcuts dialog, `Esc` close; `aria-current` on nav; status conveyed by text, not colour alone; `prefers-reduced-motion` respected. Page, sort and page size always live in the URL, so every view is linkable.

## 11.3 Security posture of a no-auth app

- **Localhost bind + TrustedHost + Origin check** ([01 §1.2](01-runtime-substrate.md)).
- **CSRF: double-submit cookie.** A middleware issues `gc_csrf` (`secrets.token_urlsafe(32)`, `HttpOnly`, `SameSite=Lax`) on the first response; every state-changing form carries the token as field `csrf` (or header `x-csrf-token` for htmx/JS), and `validate_csrf` compares with `hmac.compare_digest`. A failed check renders "That action expired — For safety, forms time out after a while. Go back and submit again." (403).
- **Tokens never rendered or stored**; `/health` reports only `github_token_present`; settings never show the token ([01 §1.8](01-runtime-substrate.md)).
- **Body caps** and **upstream error mapping** (GitHub bodies never shown; `400/502/503` defined responses).

## 11.4 Health and liveness

`build_health_snapshot` (ruling P3: one shared snapshot feeds `/health`, `/system` and the status dot): database probe (`SET LOCAL statement_timeout = 250 ms; SELECT 1`), Redis probe and token presence, each through a single-flight `_Probe` with a 0.25 s timeout, cached for **5 s** (`HEALTH_CACHE_SECONDS`) — so a polling header can never hammer a struggling database. `/health` returns booleans only.

**Polling cadence** (htmx `hx-trigger`, all visibility-gated where frequent): run status `every 2s [document.visibilityState === 'visible']`; detection status every 2 s (visible); clone progress and flush status every 1 s (visible); metrics cards every 10 s; status dot and dashboard GitHub-points card on load + every 30 s. Hidden tabs stop polling — a forgotten tab must not keep load on the server during a 6-hour detection.

## 11.5 The run page

Live phase, done/total, percent bar, **phase-relative ETA** (needs `done ≥ 2`; projections over 24 h show "estimating…"; the clock is `progress_started_at`, reset on each phase change), and a client-side ticking elapsed clock "that survives htmx swaps". "Found" shows GitHub's `total_count`; raw fetched stays under Technical details. The truncation flag is evaluated only for finished runs. Controls: Stop (`POST /runs/{id}/cancel`), Resume (failed/partial/stopped), Save filter (modal; duplicate names reported without losing the form), Replay, Export (run-scoped — "export downloads the viewed search", ruling P6/P16), Clone (top-N, three modes, disk estimate, warning below 2 GiB free), Compare-with (the previous three same-filter searches), Freeze as corpus, Detect agent use. A quality panel (`/partials/runs/{id}/quality`) loads lazily.

## 11.6 Detections, Analysis, System

- **Detections list** (15 per page) with a "Time elapsed" column and a **Flush** button that deletes leftover `clones/detect-<id>` folders not used by an active run (background, progress polled every 1 s; a finished flush shows once, then clears).
- **Detection options** (`/detections/from/{run_id}`): method chooser (API / local clone / hybrid) with pros/cons, fast mode, trace pack, agents and channels *of that pack* (switching packs rebuilds both lists and resets defaults: all agents, all supported channels except opt-in `hidden_ref`), top-N, clone depth/keep, and a live estimate partial for both methods (`hx-trigger="load, change from:#detect-form"`). Windows are fixed at 100 ([15](15-known-defects.md) X-2).
- **Detection detail**: [09 §9.3](09-detection-persistence-and-exports.md).
- **Analysis**: finished detections list; per-run report with a metric picker (selected measures in the URL); dashboard; country backfill button ([04 §4.4](04-geo-resolution.md)).
- **System** (Status / Performance / Limits): health, metrics payload (guarded so a Redis outage omits metrics instead of failing the page, ruling P13), links to Settings and Metrics.
- **Settings**: env-pinned fields read-only with "set by environment"; "Set to corpus-build limits" preset; bounds and the `max_hydrate ≤ max_candidates` rule; every save audited with before/after.
- **Metrics / SLOs** (`serve/metrics.py::THRESHOLDS`, `(direction, warn, fail)`): `graphql_remaining` lt 100 / 10 · `incomplete_results_ratio` gt 0.05 / 0.20 · `rate_422` gt 0 / 0.02 · `rate_403_429` gt 0 / 0.05 · `p95_latency_ms` gt 800 / 2,000 · `shard_coverage` lt 0.95 / 0.80 · `geo_unmatched_rate` gt 0.40 / 0.60. Missing values render `n/a`; Redis-backed limiter state degrades instead of failing.
- **Guide** (`/guide`): the in-app manual, rendered with live health.

## 11.7 Performance rules for pages

- Bounded engine (15 s statement timeout) for heavy pages, 503 on timeout ([01 §1.5](01-runtime-substrate.md)).
- Paginate everything: runs and results tables (50 per page, previews 20), detections (15), detection repos (25, ≤ 300 evidence rows each).
- Never compute dropdowns from `SELECT DISTINCT` over evidence: facet table or skip scan ([09 §9.2](09-detection-persistence-and-exports.md)).
- Analysis reads a cached snapshot ([10 §10.4](10-analysis.md)).
- Detail lookups batched (`_detail_map`, 5,000 ids per query).
