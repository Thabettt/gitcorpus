# 04 — Geo resolution: free text → country, honestly

[← index](README.md) · [← 03 Find pipeline](03-find-pipeline.md) · [05 Corpora & imports →](05-corpora-and-imports.md)

Owner country is the one enrichment that touches every layer: a Find can filter on it (`owner_country`), every detection run annotates it ([07 §7.2](07-api-detection.md)), and the analysis pages break adoption down by country and national income group ([10](10-analysis.md)). GitHub stores only a free-text `location` ("🇩🇪 Berlin", "Lagos", "🌍 remote", "Earth", often empty). The resolver's whole philosophy is in its docstring: "Independent strong signals must agree. Conflicting countries, ambiguous bare cities/codes, non-locations and supranational regions deliberately return `unmatched`: for corpus filtering, a false country is worse than an honest unknown."

Code: `enrich/geo_resolver.py` (1,868 lines — about a third of it embedded data), `enrich/geo_validation.py` (1,581), `enrich/graphql_owner_location.py`, `serve/runner.py::_resolve_owner_geo`, `serve/analysis.py::resolve_repo_countries/backfill_countries`, `scripts/geo_benchmark.py`, `scripts/backfill_run_countries.py`. Docs: `docs/geo-validation/README.md`, `annotation-policy-v1.md`, `release-gates-v1.json`, `challenge-cases-v1.jsonl`, `artifact-schema-v1.json`, `findings/06-exhaustive-parameters.md` §6.1, `docs/superpowers/plans/2026-11-08-geo-validation-research-grade.md`.

---

## 4.1 The confidence ladder

`exact-iso > name > region > gazetteer-city > geocoder > weak`, plus `unmatched`. A Find's `min_geo_confidence` defaults to `gazetteer-city`, so `geocoder` and `weak` assignments are excluded from country filters unless the operator explicitly lowers the floor; the release gates' `accepted_confidences` are exactly `exact-iso, name, region, gazetteer-city`.

| Tier | Meaning |
|---|---|
| `exact-iso` | a single flag emoji (regional-indicator pair, or a tag flag such as England/Scotland/Wales/Northern Ireland → `GB`), or an explicit ISO-code token that every other signal agrees with |
| `name` | a country name or alias ("USA", "Nederland", "Deutschland") |
| `region` | a subdivision name or code (state/province) that maps to one country |
| `gazetteer-city` | a city name from the curated table or the GeoNames index, agreeing with everything else |
| `geocoder` | an optional geocoder hook — **never passed by runs today**, so resolution is entirely offline |
| `weak` | only the blog ccTLD or a timezone band that identifies exactly one country |

## 4.2 The algorithm (`resolve_location`, `_text_outcome`)

1. **Guards.** `None`/blank → unmatched; more than `_MAX_LOCATION_CHARS = 512` characters → unmatched.
2. **Flags.** Regional-indicator pairs and tag flags are decoded; **two different flags → unmatched** (a "🇺🇸🇩🇪" profile is not a country). A single flag wins as `exact-iso` unless the text is ambiguous or yields a *conflicting non-weak* country, in which case → unmatched; a text result that is only `weak` loses to the flag.
3. **Normalise.** Contact-like fragments (emails, URLs, handles) are removed; variation selectors skipped; Latin accents folded via decomposition "without damaging other scripts"; dotted acronyms (`U.S.A.`) collapsed. The text is split into candidates on `/ | , • ; : ( ) [ ] { }`, newlines, and spaced dashes ("Berlin / NYC" → two candidates).
4. **Place hits from n-grams of each candidate**, non-overlapping:
   - **cities** — the curated `_GAZETTEER_RAW` + `_EXTRA_CITIES_RAW` tables first (with a designated *primary* country for names that exist in several), then the lazily built GeoNames index from `geonamescache` (CC BY 4.0; names < 3 chars and unknown country codes skipped). A GeoNames name present in several countries has a **dominant** country only if its most populous instance is ≥ 3× the next (`ranked[0] < ranked[1] × 3 → no dominant`). Blocklists keep non-places out: `_EXTERNAL_CITY_BLOCKLIST` (atlantis, gotham, metropolis, mars, moon, paradise, solana, bay), `_NON_LOCATION_WORDS` (remote, earth, internet, home, cloud, online, worldwide, global, mars, moon, metaverse …) and `_NON_LOCATION_PHRASES` ("planet earth", "the internet", "the world", "international space station"), `_SUPRANATIONAL_PHRASES` (europe, european union, emea, apac, latam, mena, middle east, scandinavia, balkans …); `georgia`, `jersey` and `korea` are ambiguous country aliases ({GE,US}, {JE,US}, {KR,KP}), and country aliases are never read as cities;
   - **regions** — subdivision names and codes (`_REGION_NAMES`, `_REGION_CODES`); `georgia` and `victoria` are explicitly ambiguous region names;
   - **countries** — aliases from `_COUNTRY_ALIASES_RAW` + `_EXTRA_COUNTRY_ALIASES_RAW`;
   - **codes** — trailing two/three-letter tokens, read *contextually* only when other place evidence exists (a bare `CA` could be Canada or California).
5. **Containment pruning.** A city whose phrase sits inside a region or country phrase but names a different country is dropped (e.g. a city named like part of a country name); an ambiguous region-named city is dropped when another city corroborates the region.
6. **Agreement.** Each evidence kind (name, region, code, city) yields an option set; a conflict *within* a kind → unmatched (ambiguous). Across kinds, the options are **intersected**:
   - exactly one country → the strongest tier present: `exact-iso` if a code token was an exact ISO match, else `name`, else `region`, else `gazetteer-city`;
   - more than one → if the only evidence is cities and they share one primary country (and none is in `_BARE_AMBIGUOUS_CITIES` — athens, cambridge, columbia, dublin, georgetown, hamilton, jerusalem (in three scripts), kingston, melbourne, plymouth, reading, richmond, san jose, victoria), that primary as `gazetteer-city`; else a unique weak hint inside the intersection decides (`weak`); else unmatched;
   - an unresolved code collision with nothing else → unmatched ("A bare two-letter token colliding with a subdivision is not safe to guess").
7. **No place evidence at all.** Supranational or non-location text → unmatched; else geocoder (unused); else weak hints: blog ccTLD (`_CC_TLDS`, excluding the 23 genericised ccTLDs in `_GENERICIZED_CC_TLDS` — `.io`, `.ai`, `.co`, `.me`, `.tv`, `.gg`, `.sh`, `.so`, `.to`, `.ly`, `.fm`, `.cc` …) and timezone band (`_TZ_BANDS`, rounded to 15 minutes, only if the band has exactly one country — ruling R37 "weak tz tiebreak only for guaranteed-unique bands"). One weak country → `weak`; several → unmatched.

Version: `GEO_RESOLVER_VERSION = "2026-11-precision-v1"`. Results are memoised in-process (`_MEMO_MAX = 4096` entries).

## 4.3 Caching and versioning

- `geo_cache(normalized, country_iso, confidence, raw_sample, resolver_version, hits, updated_at)`: lookups filter on `resolver_version == GEO_RESOLVER_VERSION`, so **a changed resolver can never reuse a stale classification**; puts upsert with `hits + 1`. Batched reads 1,000 keys at a time.
- `owners.country_iso / geo_confidence / geo_version` hold the per-owner answer; migration 0019 added `geo_version`, versioned the cache, and "clears only the mutable derived country/confidence fields on `owners`; stored raw locations and frozen `run_items` are preserved".
- Owners with no stored location are fetched (GraphQL owner-location batches, `enrich/graphql_owner_location.py`) **only when a country filter needs them**. Confirmed no-location owners are stored as `unmatched` with `location_raw`/`country_iso` NULL "so later runs do not re-fetch them" (GraphQL batch ruling R7).

## 4.4 Countries in detection runs

`serve/detect.py::_annotate_payload_countries` → `serve/analysis.resolve_repo_countries(engine, repo_ids)`: resolves owners from **stored** `location_raw` and `blog` only — "nothing is guessed and no GitHub request is made" — writes owner updates, and stamps `(country_iso, geo_confidence)` on each payload item before the snapshot. A failure here is a warning, never a failed detection.

Run #166's 17,757 repos: **unmatched 9,269 (52.2%)** · name 5,598 (117 countries) · gazetteer-city 1,498 (69) · region 1,100 (7) · weak 201 (52) · exact-iso 91 (31) → **8,488 with a country (47.8%)**, of which 8,287 at or above the default `gazetteer-city` floor.

Gaps can be narrowed after the fact without touching detection evidence:
- `POST /analysis/{run_id}/country-backfill` (console) resolves missing owner countries for a detection's analysis (`backfill_countries`, batches of 500, optional `retry_unmatched`);
- `scripts/backfill_run_countries.py --run-id ID --freeze-only` refreshes a stored run "without spending GitHub requests" and drains every remaining owner by default (`--repeat` is a deprecated no-op).

## 4.5 Validation as research, not as a test suite

Unit tests prove the rules do what they say; they cannot prove the rules are *right*. `scripts/geo_benchmark.py` implements a blinded validation workflow (`docs/geo-validation/README.md`):

1. `sample --size 3000 --seed 20261108`: a deterministic, content-hashed, **de-identified** sample (no login, GitHub id, repository identity, full website hostname or URL path; only the website's final TLD) with frozen annotation policy, artifact schema, adversarial challenge corpus and release gates, stratified with recorded sampling probabilities; related normalised location families are kept within one split.
2. `pack` ×2 with unrelated seeds: blinded packs for two independent annotators — prediction, confidence, frequency, stratum and weight are absent.
3. `annotate`: a resumable terminal workflow (autosave per case); annotators follow `annotation-policy-v1.md` and must not search for owners.
4. `adjudicate`: exact agreements retained; only disagreements go to a third adjudicator; `finalize`.
5. `evaluate --split holdout --bootstrap 1000`: unique-evidence and owner-weighted estimates; production-threshold and all-assignment views; precision, wrong-assignment rate, resolvable recall, coverage, abstention quality; **conservative 95% intervals combining a stratified bootstrap and effective-sample Wilson bounds**; per-confidence, per-script and per-evidence-shape results; error-case JSONL/CSV; publication Markdown; a SHA-256 audit index (`verify`). The command exits non-zero when a gate fails.

**Release gates** (`release-gates-v1.json`, 22 gates): evaluation on the untouched **holdout only**; ≥ 2,000 gold cases; challenge corpus ≥ 30 cases with a **100%** pass rate; independent exact agreement ≥ 0.85 and Cohen's κ ≥ 0.80; production-threshold **precision lower bound ≥ 0.98** and **wrong-assignment upper bound ≤ 0.02**, each both per unique evidence string and owner-weighted; per-tier minimum samples (exact ISO 100, name 250, region 150, city 250) and precision lower bounds (exact ISO 0.96, name 0.98, region 0.97, city 0.97); organisations ≥ 100 assigned cases at ≥ 0.95; and a non-Latin-script gate (≥ 20 cases, lower bound ≥ 0.84) "calibrated to the finite non-Latin evidence present in the current population, not a weaker point-accuracy target" ("even one observed error can fail that gate"). Development diagnostics may be inspected (`--informational`), but holdout labels and error cases may not be looked at while tuning.

**Status.** The workspace `geo-benchmarks/geo-v1` exists: a 3,000-case sample drawn 2026-11-08 (`benchmark_id geo-v1-cad96adeedc1-s20261108-n3000`) and two blinded annotator packs. Its manifest says `state: sampled-unlabeled` — no annotations have been made, so **no accuracy claim exists yet**; the resolver's precision is designed-for, not measured. Still true on 2026-12-05. The cluster's unified-paper analysis plan (outside this repo) makes geography a main research question that counts as confirmatory only if the resolver passes these release gates, so labelling this benchmark is now required work.

**Reporting language** is part of the contract: "inferred country from self-reported GitHub owner profile evidence" — "never … nationality, citizenship, legal residence, contributor location, or repository country". Benchmark workspaces (`geo-benchmarks/`) are git-ignored operator data because public location strings can still contain personal information.
