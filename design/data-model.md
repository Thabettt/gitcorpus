# Data Model

**Date**: 2026-09-29 (updated 2026-10-07; schema facts re-checked 2026-12-03). Implements spec entities + `05` A3/A11 + efficiency review I5 + deep-research D10. Postgres 17+; Alembic migrations; partition by `id` range at scale.

**The one-paragraph version**: this is the schema of record. Everything is keyed on immutable GitHub IDs — never on names, because names change — with tombstones instead of deletes, ETags for cheap revalidation, and per-table vacuum/retention tuning so a large crawl stays healthy. Sixteen tables are implemented today (migrations `0001`–`0027`): the core repo/owner/geo/shard/audit set; the console's runs/run_items/saved_filters, the single-row app_settings, and corpora; the detection tables trace_packs, detection_evidence, detection_repo_filters and detection_checkpoints; and analysis_snapshots. One thesis table (validation_samples) is designed here but not built. Where this document and the migrations disagree, **the migrations are the authority**; this file explains the intent.

> **Status note (2026-12-03)**: the DDL below matches the implemented migrations for the core tables (check `migrations/versions/` for exact constraints). The console tables were amended by migration `0004` (see the note there). Later migrations added `app_settings` (`0008`), `corpora` (`0009`), the `runs` progress columns (`0010`–`0011`), the detection tables (`0016`, `0018`, `0026`), and `analysis_snapshots` (`0021`); see the tables further down.

## Conventions

- PK is always the immutable GitHub `id BIGINT` for repos/owners. `full_name`/`login` are mutable → `UNIQUE` + history, never PK.
- Timestamps `timestamptz`. Counts `INTEGER` (widen to `BIGINT` if GitHub grows past 2B). JSONB for schemaless maps (`custom_properties`, SLO labels).
- Tombstones, never hard deletes (`deleted_at`). ETag columns for conditional hydrate.
- `repos` uses `fillfactor=80` (HOT-friendly: no-op upserts are gated in the app first — `ON CONFLICT ... WHERE` still writes WAL + takes locks); BRIN on `pushed_at` only if insert order correlates with it, else btree (PG16+ BRIN is HOT-safe).
- Per-table autovacuum (set in `0001`): `autovacuum_vacuum_scale_factor=0.02`, `autovacuum_vacuum_insert_scale_factor=0.02` on `repos`/`audit_log`; autovacuum OFF during initial load + `VACUUM ANALYZE` after.
- Retention (planned, not implemented): `audit_log` monthly partitions via `pg_partman` + `pg_cron` (drop, never giant `DELETE`); staging tables per-batch `UNLOGGED` (visible cross-workers; TEMP is session-private) — never flip the main table (full rewrite + replica break).

## Tables

### repos (one row per GitHub repo id)

```sql
CREATE TABLE repos (
  id            BIGINT PRIMARY KEY,          -- immutable GitHub repo id
  node_id       TEXT NOT NULL,
  full_name     CITEXT NOT NULL UNIQUE,      -- owner/name, mutable → history table
  owner_id      BIGINT NOT NULL REFERENCES owners(id),
  name          TEXT NOT NULL,
  description   TEXT,
  homepage      TEXT,
  language      TEXT,                        -- primary, nullable
  license_spdx  TEXT,                        -- nullable; NOASSERTION/other preserved
  topics        TEXT[] NOT NULL DEFAULT '{}',
  visibility    TEXT NOT NULL,               -- public/private/internal
  fork          BOOLEAN NOT NULL DEFAULT FALSE,
  parent_full_name TEXT,                     -- fork chain (nullable)
  source_full_name TEXT,
  archived      BOOLEAN NOT NULL DEFAULT FALSE,
  disabled      BOOLEAN NOT NULL DEFAULT FALSE,
  mirror_url    TEXT,
  is_template   BOOLEAN NOT NULL DEFAULT FALSE,
  size_kb       INTEGER,
  stargazers    INTEGER NOT NULL DEFAULT 0,
  forks_count   INTEGER NOT NULL DEFAULT 0,
  watchers      INTEGER NOT NULL DEFAULT 0,
  open_issues   INTEGER NOT NULL DEFAULT 0,
  default_branch TEXT,
  has_wiki      BOOLEAN, has_issues BOOLEAN, has_projects BOOLEAN,
  has_pages     BOOLEAN, has_discussions BOOLEAN, has_pull_requests BOOLEAN,
  custom_properties JSONB NOT NULL DEFAULT '{}',
  created_at    TIMESTAMPTZ,
  pushed_at     TIMESTAMPTZ,                 -- current push state (ran_at snapshot)
  updated_at    TIMESTAMPTZ,
  etag          TEXT,                        -- hydrate conditional
  deleted_at    TIMESTAMPTZ,                 -- tombstone (404 → set, never delete)
  indexed_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX repos_pushed_idx ON repos (pushed_at) WHERE deleted_at IS NULL;
CREATE INDEX repos_updated_idx ON repos (updated_at) WHERE deleted_at IS NULL;
CREATE INDEX repos_stars_idx ON repos (stargazers DESC) WHERE deleted_at IS NULL;
CREATE INDEX repos_owner_idx ON repos (owner_id) WHERE deleted_at IS NULL;
-- GIN(topics): build AFTER bootstrap COPY (see upserts), not during:
-- CREATE INDEX repos_topics_gin ON repos USING GIN (topics);
```

### full_name_history (rename/transfer chain)

```sql
CREATE TABLE full_name_history (
  id          BIGSERIAL PRIMARY KEY,
  repo_id     BIGINT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
  full_name   CITEXT NOT NULL,
  seen_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX fnh_repo_idx ON full_name_history (repo_id, seen_at);
```

### owners (users + organizations, cached by id)

```sql
CREATE TABLE owners (
  id            BIGINT PRIMARY KEY,          -- GitHub user/org id
  login         CITEXT NOT NULL UNIQUE,      -- mutable → re-resolve, keep id
  type          TEXT NOT NULL,               -- User/Organization
  location_raw  TEXT,                        -- free-text, nullable
  country_iso   CHAR(2),                     -- resolver output, nullable
  geo_confidence TEXT,                       -- exact-iso/name/region/gazetteer-city/geocoder/weak; unmatched = NULL country
  geo_version    TEXT,                       -- 0019: resolver rules/data version that produced the answer
  company       TEXT, blog TEXT,
  etag          TEXT,
  synced_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

### geo_cache (normalized location → resolution, shared across owners)

```sql
CREATE TABLE geo_cache (
  normalized  TEXT PRIMARY KEY,              -- lowercased, emoji-split, trimmed
  country_iso CHAR(2),
  confidence  TEXT NOT NULL,
  raw_sample  TEXT,                          -- nullable since 0002
  resolver_version TEXT NOT NULL DEFAULT 'legacy',  -- 0019
  hits        INTEGER NOT NULL DEFAULT 1,
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

### shards (discovery work units — within-run only, live-only)

```sql
CREATE TABLE shards (
  id              BIGSERIAL PRIMARY KEY,
  kind            TEXT NOT NULL,             -- search-range / since-range / org
  query           TEXT,                      -- q string for search-range (validated)
  range_start     TIMESTAMPTZ, range_end TIMESTAMPTZ,  -- created: window (search)
  since_id        BIGINT, since_max BIGINT,  -- ID window (since scan)
  org             TEXT,                      -- org/user scope (enum)
  tier            TEXT NOT NULL DEFAULT 'cold', -- within-run order hint only; NO cadences (live-only)
  state           TEXT NOT NULL DEFAULT 'pending', -- pending/active/done/incomplete (within-run)
  watermark       TIMESTAMPTZ,               -- ran_at snapshot (current max(pushed_at) seen; NOT a persistent cursor)
  total_count     INTEGER, fetched INTEGER DEFAULT 0,
  incomplete      BOOLEAN NOT NULL DEFAULT FALSE,
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX shards_state_idx ON shards (state, tier);
```

### audit_log (per-request, FR-010; partitioned monthly at scale)

```sql
CREATE TABLE audit_log (
  id              BIGSERIAL PRIMARY KEY,
  ts              TIMESTAMPTZ NOT NULL DEFAULT now(),
  query_hash      TEXT,                      -- sha256 of normalized params
  params          JSONB NOT NULL,            -- q/sort/order/per_page/page (full)
  etag_sent       TEXT, status INTEGER NOT NULL,
  rl_limit INTEGER, rl_remaining INTEGER, rl_reset BIGINT, rl_resource TEXT,
  retry_after     INTEGER, link_next BOOLEAN,
  total_count     INTEGER, incomplete_results BOOLEAN,
  token_fp        TEXT NOT NULL,             -- hash, never raw token
  latency_ms      INTEGER NOT NULL,
  rl_used         INTEGER,                   -- 0014: points used at response time
  run_id          BIGINT,                    -- 0014: run attribution (plain BIGINT, not FK)
  phase           TEXT                       -- 0014: count/discovery/hydration/enrich
);
CREATE INDEX audit_ts_idx ON audit_log (ts);
CREATE INDEX audit_run_idx ON audit_log (run_id);   -- 0014
```

**Amendment (migration `0014`)**: audit rows gained `rl_used`, `run_id`, and `phase` (plus `audit_run_idx`) for per-run, per-phase point attribution; `app_settings.graphql_batch_size`'s server default moved 20→29 with a one-time alignment of existing rows. `run_id` is deliberately a plain `BIGINT` — audit_log is append-only log data and must not couple to run-row lifecycle.

## Console tables (US4, migration `0003_console.py` — ruling R38)

`runs`, `run_items`, `saved_filters` — exact DDL and lifecycle in `console-spec.md` §Backend additions. Run history is operator-triggered artifacts (no background jobs); `run_items` snapshots power history/diff.

**Amendment (migration `0004`, ruling R55)**: `run_items.repo_id` became nullable with `ON DELETE SET NULL` and a surrogate `id` was added, so a run snapshot survives a repo purge; the unique `(run_id, repo_id)` is retained. The `0004` downgrade is lossy for rows with a `NULL` `repo_id` (documented in the migration).

**Amendment (migrations `0010`–`0011`, run controls)**: `runs` gained `progress_phase`, `progress_done`, `progress_total`, `progress_updated_at` (`0010`) and `progress_started_at` (`0011`), written by a throttled reporter (1 s; phase changes immediate) while a run is live and cleared at terminal status and by orphan recovery. The status vocabulary gained `cancelled` (shown as "Stopped"), which — like `failed` and `partial` — remains resumable.

**Amendment (migration `0016`, detection runs)**: `runs` gained `kind` (`find` by default, `detect` for a detection run), `source_run_id` (self-FK to the search run a detection run reads from) and `result_summary` (JSONB); `run_items` gained `detection` (JSONB, the per-repo detection result).

**Amendment (migration `0020`, analysis fields)**: `run_items` gained `repo_created_at` and `commit_count`, and an index for the analysis reads.

## Tables added after the first draft (implemented)

| Table | Migration | Purpose |
|---|---|---|
| `app_settings` | `0008` (+ `0012`, `0013`, `0015`, `0017`, `0024`) | Single-row run limits and toggles (`max_shards`, `max_candidates`, `max_hydrate`, `max_enrich`, `request_deadline_seconds`, `graphql_batch`, `graphql_batch_size` 1–50, `limiter_max_concurrent` 1–100, `adaptive` on/off, `discovery_concurrency` 1–64, `detect_concurrency` 1–64, `detect_token_mode` `single`/`pool4`); editable at `/settings` (one-click corpus preset: 1,000 shards; 100,000 candidates/hydrate/enrich; 24 h deadline; batch 29; concurrency 32; discovery 32; detection 64), env-pinnable |
| `corpora` | `0009` | Named frozen corpora: unique name, `source_run_id` FK → runs, note, `repo_count`, `frozen_at` |
| `trace_packs` | `0016` (+ `0025`) | Frozen detection packs keyed by `version`: `authors`, `files`, `branches`, `labels`, `bots`, `generic_weights`, `exclusions` (JSONB), `frozen_at`; `0025` added `schema_version` (default 1) and `document` (the full schema-v2 pack JSON) |
| `detection_evidence` | `0016` (+ `0023`, `0025`) | One row per matched signal: `run_id`, `repo_id`, `agent`, `channel`, `evidence` JSONB, `pack_version` FK → trace_packs, `detected_at`. `0023` allowed the `content` channel; `0025` added the lifecycle fields (`family_id`, `family_name`, `observed_as`, `variant`, `rule_id`, `rule_lifecycle`, `evidence_semantics`, `forge`, `role`, `confidence`, `provenance_ref`, `is_current`, `is_historical`, `metric_eligibility`, `explanatory_note`). Indexes from `0022`, `0025` and `0027` |
| `detection_repo_filters` | `0018` | Compact facet table: one `(run_id, repo_id, agent, channel)` row per agent/channel pair a repo has evidence for, so the detection page's agent and channel filters avoid scanning `detection_evidence` |
| `analysis_snapshots` | `0021` | One cached analysis per run: `schema_version`, `source_finished_at`, `generated_at`, `build_seconds`, `payload` JSONB |
| `detection_checkpoints` | `0026` | Per-repo checkpoints for git and hybrid detection runs: `(run_id, repo_id)`, `clean`, `contribution` JSONB; a resume keeps repos that finished cleanly |

## Planned tables (designed, not implemented)

`trace_packs`, first designed here, is now implemented (see the table above). `validation_samples` is kept as design intent; it does not exist in the database.

```sql
-- PLANNED (not implemented)
CREATE TABLE validation_samples (
  id          BIGSERIAL PRIMARY KEY,
  repo_id     BIGINT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
  channel     TEXT NOT NULL,                 -- commit/file/branch/pr
  stratum     TEXT NOT NULL,                 -- sampling stratum
  label_a     TEXT, label_b TEXT,            -- double labels
  adjudicated TEXT,                          -- final label after disagreements
  pack_version TEXT NOT NULL REFERENCES trace_packs(version),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX vsamp_repo_idx ON validation_samples (repo_id);
```

## Lifecycle rules (enforced in `store/lifecycle.py`)

1. Upsert on `id` only (`ON CONFLICT (id) DO UPDATE`); `full_name` conflicts insert history rows, never new repo rows.
2. `GET` 200 with `full_name` mismatch → update `repos.full_name` + history row. `301` → follow, same. `404` → set `deleted_at=now()` (quarantine from serve; purge after retention window).
3. Live-only snapshot (no persistent watermark): record current `max(pushed_at)` per shard at `ran_at`; `id`-dedupe absorbs overlap pages within the run. No 1h overlap reads across runs, no tier cadences.
4. Bootstrap: `COPY` (TEXT + `ON_ERROR ignore + REJECT_LIMIT` — PG18 forbids ON_ERROR in BINARY mode and binary silently truncates out-of-range ints, ruling R23) into per-batch `UNLOGGED` staging → merge → rebuild GIN; `INSERT...ON CONFLICT` for steady-state deltas only; `COPY ... ON_ERROR ignore` (PG17+) tolerates dirty payloads (`tuples_skipped` accounting), with `REJECT_LIMIT 100` added only on PG18+ where the server supports it; never row-by-row for >100k rows.

## Indexes recap

- `repos(pushed_at)`, `repos(updated_at)`, `repos(stargazers DESC)`, `repos(owner_id)` (all `WHERE deleted_at IS NULL`); `GIN(topics)` post-bootstrap.
- `owners(login)`, `geo_cache` PK lookup, `shards(state, tier)`, `audit_log(ts)`.

## Implemented table set (16)

`owners`, `repos`, `full_name_history`, `geo_cache`, `shards`, `audit_log`, `runs`, `run_items`, `saved_filters`, `app_settings`, `corpora`, `trace_packs`, `detection_evidence`, `detection_repo_filters`, `analysis_snapshots`, `detection_checkpoints` — asserted by `tests/integration/test_models_migrations.py`, which also exercises the downgrade chain.
