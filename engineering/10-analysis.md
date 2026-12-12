# 10 — Analysis: from evidence rows to findings

[← index](README.md) · [← 09 Persistence & exports](09-detection-persistence-and-exports.md) · [11 Console →](11-console.md)

A finished detection feeds three read-only surfaces: the per-run **analysis report** (`/analysis/{run_id}`), the chart **dashboard** (`/analysis/{run_id}/dashboard`), and **Compare stacks** (`/compare`, client-side, over exported CSVs). All of them read the frozen `run_items.detection` documents and `detection_evidence`; none calls GitHub. This file covers the statistical contract, the snapshot cache, and run #166's numbers.

Code: `serve/analysis.py`, `serve/analysis_dataset.py`, `serve/adoption_metrics.py`, `serve/analysis_diagnostics.py`, `serve/analysis_dashboard.py`, `serve/analysis_explanations.py`, `serve/countries.py` + `serve/data/country_wealth.json`, `serve/compare.py` + `static/compare.js`, templates `analysis*.html`, `static/analysis-dashboard.js`. Docs: `docs/analysis-diagnostics-plan.md`, `docs/analysis-diagnostics-progress.md`, `design/adoption-window.md`, `docs/detection-tiers.md`.

---

## 10.1 Populations (the denominators everything uses)

| Population | Definition | Run #166 |
|---|---|---:|
| scanned | every `run_items` row of the detection | 17,757 |
| unavailable | `detection.unavailable = true` | 219 |
| readable | non-null document, not unavailable | 17,538 |
| with agent | `detection.agents` contains anything other than `Generic` | 12,974 |
| complete-channel eligible | readable **and** every channel selected in the frozen spec has status `ok` | used by D1–D3 |
| failed | `detection.failure_class IS NOT NULL` | **0** (see below) |

Adoption: **73.1% of scanned, 74.0% of readable** (run #166, broad definition). Every panel reads `detection->'agents'`, so runs made with PR #6's code (on `main` since `afd01f3`) report coding-agent adoption with no analysis change; run #166's evidence under that definition gives 12,704 (71.5% of scanned) once rebuilt with the `2026-12-01` family filing, 12,730 under its original pack. The headline is reported as two bounds (decision ledger 14.9): run #166 gives 10,033 (56.5%) with evidence of use against the 12,704 (71.5%) configured-or-used figure; the lower bound is in the summary's `repos_with_use_evidence` and the per-repo `use_evidence_families`, not in these panels yet. AI code review alone is in the summary's `repos_review_only`, not in these panels yet ([07 §7.8](07-api-detection.md), decision ledger 14.9). Missing, malformed, unselected, failed, partial, unavailable and observed-zero states are kept distinct; Unknown metadata strata are preserved, never coerced or dropped (plan, "Shared population rules").

The `failed = 0` is a definitional artefact worth knowing: when run #166 ran, API detection's crash path (`orchestrator._failed_scan(candidate, exc)`) passed no `failure_class`, so its 20 `KeyError: 'path'` repos count as *unavailable* but not as *failed*. Since PR #6 the crash path passes `failure_class="fatal"`, so new API runs count crashes as failed, as git runs always did (`dead`, `transient`, `local`, `fatal`; `detect/gitio.py`). ([15](15-known-defects.md) D-11.)

## 10.2 The thirteen headline measures (`ANALYSIS_METRICS`)

| Key | What it reports | Implementation notes |
|---|---|---|
| `agent_share` | repos per agent as a share of scanned and of readable | `jsonb_array_elements_text(detection->'agents')`, `Generic` excluded |
| `generic_markers` | `AGENTS.md`-style shared markers and content fallbacks, "kept visible but excluded from every agent count" | added 2026-11-11 when `Generic` was demoted from pseudo-agent to marker (the 12 → 13 change) |
| `agents_by_country` | repo counts per country × agent; Unknown is its own bucket | country = `COALESCE(run_item, owner)` |
| `adoption` | share with ≥ 1 agent + the adoption-level mix | |
| `adoption_by_country` | repo-weighted adoption per country | |
| `size_vs_adoption` | adoption by repo size bucket (`<100 KB`, `100–500 KB`, `0.5–2 MB`, `2–10 MB`, `10–50 MB`, `50–200 MB`, `≥200 MB`) with per-agent rates | `repos.size_kb` |
| `agent_debut` | earliest observed signal per agent | taken from diagnostic D4 (robust debut), not a raw minimum |
| `fingerprint_debut` | earliest signal of the top 5 (`FINGERPRINT_LIMIT`) file/branch/trailer/author/label/issue fingerprints per agent | |
| `country_wealth` | GDP per capita and World Bank income group vs adoption | countries need ≥ 10 repos (`WEALTH_MIN_REPOS`) |
| `birth_cohort` | cross-sectional use in the installed base vs post-cutoff creation quarters | `STUDY_CUTOFF = 2025-01-01` |
| `star_tiers` | adoption and median commit ratio by star tier | |
| `commit_depth` | adoption by frozen lifetime commit count, with recent-window coverage | |
| `language_adoption` | adoption by primary language, with each language's top agent | |

Strata smaller than `SMALL_STRATUM_N = 10` are flagged; every binomial estimate carries numerator, denominator, percent and a **Wilson 95% interval** (`adoption_metrics._wilson`).

**The adoption window** (`design/adoption-window.md`, 2026-10-04): the study keeps **all repositories** and windows **commits**, rather than excluding repos created before a cutoff — repo-level exclusion "would throw away the installed base, which is where adoption actually happens". Coding agents arrived in waves (Copilot GA Jun 2022, Aider May 2023, Devin Mar 2024, Claude Code Feb 2025, Codex CLI/cloud Apr–May 2025, `AGENTS.md` Aug 19 2025, Cursor 2.0 Oct 29 2025), and detectors have a "birthday" (a trace cannot exist before its tool), so a single-product cutoff is rejected; `birth_cohort` splits the corpus into "Existing before cutoff" (installed base) and post-cutoff creation quarters around 2025-01-01. Repos with no recorded creation date (run #87's 72 import placeholders) are excluded from cohorts instead of forming an "Unknown" cohort.

## 10.3 The six diagnostics (`serve/analysis_diagnostics.py`)

Locked in the 2026-11-10 plan to make the headline numbers defensible:

- **D1 Evidence robustness envelope** — on the complete-channel-eligible denominator: *broad* (≥ 1 non-bot facet), *behavioral* (author, commit-trailer or PR-metadata evidence), *corroborated* (≥ 2 declared non-bot channel families), *structural-only* (committed file/config evidence, no behavioral), *strict* (behavioral or corroborated). The broad-minus-strict gap is labelled "a sensitivity gap, never a confidence interval".
- **D2 Observation and eligibility coverage** — readable, complete-channel, successful file scan, valid commit denominator, observed history coverage, full-history coverage, by country/language/star tier/commit tier; `not_applicable` (not zero) when the run didn't select the channel family; runs predating the history-coverage fields render `n/a` with a reason (run #101's documents have no `history_coverage` keys — "absent metadata, not zero coverage").
- **D3 Owner-cluster robustness** — owner-weighted vs repo-weighted adoption on the same eligible owner clusters; repos per owner; top-1/top-5 owner concentration; deterministic owner-cluster bootstrap intervals when ≥ 10 clusters; `User` and `Organization` reported separately, "never pool them into a person-level claim".
- **D4 Robust debut distributions** — one valid signal date per repo per agent; P0/P10/P50 with a documented deterministic quantile; dated-evidence coverage with Wilson interval; earliest repo creation kept as a separate bound; all dates "bounded observations, never true first use".
- **D5 Adoption-intensity distributions** — among repos with a valid ratio in [0, 1]: P25/P50/P75/P90 of `commit_ratio` among recent adopters (`> 0`), zero-recent-use share, pervasive share at the preregistered `≥ 0.20`; empirical distribution for an ECDF without one row per repo in HTML; missing ratios never coerced to zero.
- **D6 Multi-agent co-use** — canonical distinct non-bot agent set per repo; repo bands `1`, `2–5`, `6–9`, `10+`; per-owner union of agents across the run with bands `1`, `2`, `3`, `4–6`, `7–9`, `10+` (User/Organization separate); exact sets ranked by owner count desc then lexical key; band counts and exact-set counts must reconcile exactly.

**Wealth robustness**: unweighted country-level Pearson on `log2(GDP per capita)` vs repo-weighted adoption, plus Spearman ρ (average ranks), OLS slope in percentage points per doubling of GDP, deterministic country bootstrap intervals (valid replicate count reported), leave-one-country-out ranges, Cook's distance and influential-country deltas; ≥ 3 qualifying countries for coefficients, ≥ 5 for bootstrap/influence; language "explicitly descriptive and non-causal".

## 10.4 The snapshot cache (`analysis_payload`)

- One authoritative payload per run: `{totals, country, results{13 measures}, diagnostics{robust_debut, owner_cluster, adoption_intensity, multi_agent_co_use, evidence_robustness, observation_coverage}}`. The report projects selected measures from it; the dashboard only reshapes it for Chart.js — "Make the dashboard consume that same snapshot".
- Stored in `analysis_snapshots` (migration 0021) with `schema_version = ANALYSIS_SNAPSHOT_VERSION = "analysis-2026-11-11-v6"`, `source_finished_at` (the run's `finished_at`), `generated_at`, `build_seconds`.
- **Validity**: a saved snapshot is used only if the run is `done`/`partial`, the version matches **and** `source_finished_at == runs.finished_at` — a resumed or re-finished run invalidates itself without bookkeeping. Bumping the version string invalidates every cached snapshot at once.
- **Stampede guard**: a per-run `threading.Lock` (double-checked) so concurrent requests build an uncached run once.
- **Built at completion**: `execute_run` calls `refresh_analysis_snapshot(force=True)` for every finished detection, inside a try/except — a projection failure never fails the detection ([01 §1.3](01-runtime-substrate.md)). Explicit invalidation on reset/resume and owner-country backfill (`invalidate_analysis_snapshot`).
- Run #166: built 2026-11-15 21:19:26, 44 s after the run finished, **`build_seconds` 44.26**, payload 174,031 bytes (TOAST-compressed JSONB). The 2026-11 progress log records cold-build vs warm-report/dashboard timings for detection #29 (run #101, 3,036,007 evidence rows / 53,602 facets) as the performance baseline.

## 10.5 Run #166's headline numbers (from its snapshot)

**Agent share** (repos; share of scanned / readable): Claude Code 10,941 (61.6% / 62.3%) · Codex 3,994 (22.5% / 22.8%) · Copilot 1,579 (8.9%) · Cursor 1,579 (8.9%; the tie with Copilot is a coincidence, re-counted from `run_items`) · CodeRabbit 1,143 (6.4%) · Google Antigravity / Gemini Code Assist 782 (4.4%) · OpenCode 632 (3.6%) · Devin / Devin Desktop 375 (2.1%) · Serena 277 (1.6%, an *adjacent* family — "report separately") · Pi 217 (1.2%).

**Adoption levels** (over scanned): none 10,072 (56.7%) · limited 1,684 (9.5%) · consistent 1,570 (8.8%) · pervasive 4,431 (25.0%) · experimental 0 (structurally unreachable at a 100-commit window, [07 §7.7](07-api-detection.md)). Note the two different "adoption" notions: 73.1% of repos carry a *current-presence family*, but 56.7% have a commit ratio of 0 or unknown in the last 100 commits.

**Country coverage**: 8,488 / 17,757 repos (47.8%) with a known country; 14,502 distinct owners, 7,851 owners without a country; 0 pending owners (every resolvable stored signal was already used).

Caveats the report itself carries: pack `2026-11-15`'s Aider misfiling (affects family-keyed views, not the agent-name shares above) and `.cursorrules` double status ([06 §6.10](06-trace-packs.md)); windowed depth (last 100 commits/PRs/issues, labelled as such, never a census); detection is an undercount (signing disabled, dotfiles repos, manual commits, unsigned tools — `docs/detection-tiers.md` §5).

## 10.6 Explanations and plain language (`serve/analysis_explanations.py`)

Every measure ships with an operator-facing explanation (what it counts, the denominator, what it cannot tell you), in line with the product voice: "every number/status explains itself". Debut dates are "bounded observations"; wealth relationships are "descriptive"; owner clusters are never "people".

## 10.7 Compare stacks (`/compare`)

One exported comparison CSV per language stack ([09 §9.5](09-detection-persistence-and-exports.md)) is uploaded **into the browser**; `static/compare.js` parses and compares them client-side (adoption by stack, agent mixes, a world map). It is the console's one exception to "no CDN", and a wider one than `PRODUCT.md` admits. `PRODUCT.md` lists "PapaParse and two Chart.js plugins from jsDelivr and a world map from unpkg", but `templates/compare.html:416-419` also loads **Chart.js itself** from jsDelivr: PapaParse 5.4.1, Chart.js 4.4.3, `chartjs-chart-geo` 4.3.4 and `chartjs-chart-treemap` 3.1.0, plus the `world-atlas@2.0.2` TopoJSON fetched at runtime from unpkg (`static/compare.js:2803`). So the page runs a different Chart.js (4.4.3) from the vendored copy every other page uses (`static/chart.umd.min.js`, 4.5.1), and it needs internet access. The server only renders the page (`serve/compare.py`, 16 lines) — no data leaves the machine except those library fetches. The offline equivalents are the integrated datasets in `integrated_datasets/` (Rust, Go, JS/TS runs, built by `scripts/build_integrated_csv.py` / `build_integrated_from_csvs.py` / `enrich_jsts_integrated.py`).
