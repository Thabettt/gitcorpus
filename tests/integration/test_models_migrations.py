from __future__ import annotations

import json

import pytest
from alembic import command
from conftest import UnsafeTestDatabase, assert_test_database
from sqlalchemy import CHAR, BigInteger, Integer, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from store.models import Base

TABLES = {
    "repos",
    "owners",
    "full_name_history",
    "geo_cache",
    "shards",
    "audit_log",
    "runs",
    "run_items",
    "saved_filters",
    "app_settings",
    "corpora",
    "trace_packs",
    "detection_evidence",
    "detection_repo_filters",
    "detection_checkpoints",
    "analysis_snapshots",
}

EXPECTED_COLUMNS: dict[str, dict[str, bool]] = {
    "repos": {
        "id": False,
        "node_id": False,
        "full_name": False,
        "owner_id": False,
        "name": False,
        "description": True,
        "homepage": True,
        "language": True,
        "license_spdx": True,
        "topics": False,
        "visibility": False,
        "fork": False,
        "parent_full_name": True,
        "source_full_name": True,
        "archived": False,
        "disabled": False,
        "mirror_url": True,
        "is_template": False,
        "size_kb": True,
        "stargazers": False,
        "forks_count": False,
        "watchers": False,
        "open_issues": False,
        "default_branch": True,
        "has_wiki": True,
        "has_issues": True,
        "has_projects": True,
        "has_pages": True,
        "has_discussions": True,
        "has_pull_requests": True,
        "custom_properties": False,
        "created_at": True,
        "pushed_at": True,
        "updated_at": True,
        "etag": True,
        "deleted_at": True,
        "indexed_at": False,
    },
    "owners": {
        "id": False,
        "login": False,
        "type": False,
        "location_raw": True,
        "country_iso": True,
        "geo_confidence": True,
        "geo_version": True,
        "company": True,
        "blog": True,
        "etag": True,
        "synced_at": False,
    },
    "full_name_history": {
        "id": False,
        "repo_id": False,
        "full_name": False,
        "seen_at": False,
    },
    "geo_cache": {
        "normalized": False,
        "country_iso": True,
        "confidence": False,
        "raw_sample": True,
        "resolver_version": False,
        "hits": False,
        "updated_at": False,
    },
    "shards": {
        "id": False,
        "kind": False,
        "query": True,
        "range_start": True,
        "range_end": True,
        "since_id": True,
        "since_max": True,
        "org": True,
        "tier": False,
        "state": False,
        "watermark": True,
        "total_count": True,
        "fetched": True,
        "incomplete": False,
        "updated_at": False,
    },
    "audit_log": {
        "id": False,
        "ts": False,
        "query_hash": True,
        "params": False,
        "etag_sent": True,
        "status": False,
        "rl_limit": True,
        "rl_remaining": True,
        "rl_reset": True,
        "rl_resource": True,
        "retry_after": True,
        "link_next": True,
        "total_count": True,
        "incomplete_results": True,
        "token_fp": False,
        "latency_ms": False,
        "rl_used": True,
        "run_id": True,
        "phase": True,
    },
    "app_settings": {
        "id": False,
        "max_shards": False,
        "max_candidates": False,
        "max_hydrate": False,
        "max_enrich": False,
        "request_deadline_seconds": False,
        "graphql_batch": False,
        "graphql_batch_size": False,
        "adaptive": False,
        "limiter_max_concurrent": False,
        "discovery_concurrency": False,
        "detect_concurrency": False,
        "api_token_mode": False,
        "updated_at": False,
    },
    "corpora": {
        "id": False,
        "name": False,
        "source_run_id": False,
        "note": True,
        "repo_count": False,
        "frozen_at": False,
    },
    "trace_packs": {
        "version": False,
        "authors": False,
        "files": False,
        "branches": False,
        "labels": False,
        "bots": False,
        "generic_weights": False,
        "exclusions": False,
        "schema_version": False,
        "document": True,
        "frozen_at": False,
    },
    "detection_evidence": {
        "id": False,
        "run_id": False,
        "repo_id": False,
        "agent": False,
        "channel": False,
        "evidence": False,
        "pack_version": False,
        "family_id": True,
        "family_name": True,
        "observed_as": True,
        "variant": True,
        "rule_id": True,
        "rule_lifecycle": True,
        "evidence_semantics": True,
        "forge": True,
        "role": True,
        "confidence": True,
        "provenance_ref": True,
        "is_current": True,
        "is_historical": True,
        "metric_eligibility": True,
        "explanatory_note": True,
        "detected_at": False,
    },
    "detection_repo_filters": {
        "run_id": False,
        "repo_id": False,
        "agent": False,
        "channel": False,
    },
    "detection_checkpoints": {
        "run_id": False,
        "repo_id": False,
        "clean": False,
        "contribution": False,
    },
    "analysis_snapshots": {
        "run_id": False,
        "schema_version": False,
        "source_finished_at": True,
        "generated_at": False,
        "build_seconds": False,
        "payload": False,
    },
}

EXPECTED_INDEXES = {
    "repos_pushed_idx": "repos",
    "repos_updated_idx": "repos",
    "repos_stars_idx": "repos",
    "repos_owner_idx": "repos",
    "repos_deleted_idx": "repos",
    "fnh_repo_idx": "full_name_history",
    "shards_state_idx": "shards",
    "audit_ts_idx": "audit_log",
    "audit_run_idx": "audit_log",
    "de_run_committed_file_repo_idx": "detection_evidence",
    "de_run_family_idx": "detection_evidence",
    "de_run_rule_idx": "detection_evidence",
    "de_run_lifecycle_repo_idx": "detection_evidence",
    "de_run_semantics_repo_idx": "detection_evidence",
    "de_run_current_repo_idx": "detection_evidence",
    "de_run_historical_repo_idx": "detection_evidence",
    "de_run_agent_channel_repo_idx": "detection_evidence",
    "de_run_channel_repo_idx": "detection_evidence",
}


@pytest.fixture(scope="module")
def migrated(alembic_config, alembic_engine: Engine) -> Engine:
    command.upgrade(alembic_config, "head")
    return alembic_engine


def _indexdefs(engine: Engine) -> dict[str, str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'")
        ).all()
    return dict(rows)


def _columns(engine: Engine, table: str) -> dict[str, dict[str, object]]:
    return {column["name"]: column for column in inspect(engine).get_columns(table)}


def _reloptions(engine: Engine) -> dict[str, list[str] | None]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT relname, reloptions FROM pg_class "
                "WHERE relnamespace = 'public'::regnamespace AND relname IN ('repos', 'audit_log')"
            )
        ).all()
    return {name: options for name, options in rows}


def test_metadata_declares_exactly_the_expected_tables():
    assert set(Base.metadata.tables) == TABLES


@pytest.mark.parametrize("table", sorted(EXPECTED_COLUMNS))
def test_columns_match_schema(migrated: Engine, table: str):
    actual = {name: column["nullable"] for name, column in _columns(migrated, table).items()}
    assert actual == EXPECTED_COLUMNS[table]


def test_primary_keys(migrated: Engine):
    inspector = inspect(migrated)
    expected = {
        "repos": ["id"],
        "owners": ["id"],
        "full_name_history": ["id"],
        "geo_cache": ["normalized"],
        "shards": ["id"],
        "audit_log": ["id"],
        "corpora": ["id"],
        "analysis_snapshots": ["run_id"],
    }
    for table, columns in expected.items():
        assert inspector.get_pk_constraint(table)["constrained_columns"] == columns


def test_repos_postgres_types(migrated: Engine):
    columns = _columns(migrated, "repos")
    assert isinstance(columns["full_name"]["type"], CITEXT)
    assert isinstance(columns["topics"]["type"], ARRAY)
    assert isinstance(columns["custom_properties"]["type"], JSONB)
    for name in ("created_at", "pushed_at", "updated_at", "deleted_at", "indexed_at"):
        assert isinstance(columns[name]["type"], postgresql.TIMESTAMP)
        assert columns[name]["type"].timezone is True


def test_owners_and_geo_cache_types(migrated: Engine):
    owners = _columns(migrated, "owners")
    assert isinstance(owners["login"]["type"], CITEXT)
    assert isinstance(owners["country_iso"]["type"], CHAR)
    assert owners["country_iso"]["type"].length == 2
    assert isinstance(owners["synced_at"]["type"], postgresql.TIMESTAMP)
    geo = _columns(migrated, "geo_cache")
    assert isinstance(geo["country_iso"]["type"], CHAR)
    assert geo["country_iso"]["type"].length == 2
    assert isinstance(geo["hits"]["type"], Integer)


def test_history_and_shard_types(migrated: Engine):
    history = _columns(migrated, "full_name_history")
    assert isinstance(history["full_name"]["type"], CITEXT)
    assert isinstance(history["seen_at"]["type"], postgresql.TIMESTAMP)
    assert history["seen_at"]["type"].timezone is True
    shards = _columns(migrated, "shards")
    assert isinstance(shards["since_id"]["type"], BigInteger)
    assert isinstance(shards["since_max"]["type"], BigInteger)
    assert isinstance(shards["range_start"]["type"], postgresql.TIMESTAMP)
    assert shards["range_start"]["type"].timezone is True
    assert isinstance(shards["fetched"]["type"], Integer)


def test_audit_log_types(migrated: Engine):
    audit = _columns(migrated, "audit_log")
    assert isinstance(audit["params"]["type"], JSONB)
    assert isinstance(audit["rl_reset"]["type"], BigInteger)
    assert isinstance(audit["latency_ms"]["type"], Integer)
    assert isinstance(audit["ts"]["type"], postgresql.TIMESTAMP)
    assert audit["ts"]["type"].timezone is True


def test_corpora_types_and_constraints(migrated: Engine):
    corpora = _columns(migrated, "corpora")
    assert isinstance(corpora["id"]["type"], BigInteger)
    assert "nextval" in (corpora["id"]["default"] or "")
    assert isinstance(corpora["source_run_id"]["type"], BigInteger)
    assert isinstance(corpora["repo_count"]["type"], Integer)
    assert isinstance(corpora["frozen_at"]["type"], postgresql.TIMESTAMP)
    assert corpora["frozen_at"]["type"].timezone is True
    inspector = inspect(migrated)
    assert inspector.get_pk_constraint("corpora")["constrained_columns"] == ["id"]
    foreign_keys = inspector.get_foreign_keys("corpora")
    assert foreign_keys[0]["referred_table"] == "runs"
    assert foreign_keys[0]["constrained_columns"] == ["source_run_id"]
    unique = {tuple(item["column_names"]) for item in inspector.get_unique_constraints("corpora")}
    assert ("name",) in unique


def test_server_defaults(migrated: Engine):
    expected = {
        ("repos", "topics"): "'{}'",
        ("repos", "custom_properties"): "'{}'",
        ("repos", "fork"): "false",
        ("repos", "stargazers"): "0",
        ("repos", "indexed_at"): "now()",
        ("owners", "synced_at"): "now()",
        ("full_name_history", "seen_at"): "now()",
        ("geo_cache", "hits"): "1",
        ("geo_cache", "resolver_version"): "legacy",
        ("geo_cache", "updated_at"): "now()",
        ("shards", "tier"): "'cold'",
        ("shards", "state"): "'pending'",
        ("shards", "incomplete"): "false",
        ("shards", "updated_at"): "now()",
        ("audit_log", "ts"): "now()",
        ("corpora", "frozen_at"): "now()",
        ("app_settings", "discovery_concurrency"): "32",
        ("app_settings", "detect_concurrency"): "32",
        ("app_settings", "api_token_mode"): "single",
        ("app_settings", "graphql_batch_size"): "29",
        ("app_settings", "adaptive"): "false",
        ("trace_packs", "schema_version"): "1",
    }
    for (table, column), fragment in expected.items():
        assert fragment in (_columns(migrated, table)[column]["default"] or "")


def test_discovery_concurrency_check_constraint(migrated: Engine):
    with migrated.begin() as connection:
        connection.execute(
            text("INSERT INTO app_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        )
    with migrated.connect() as connection:
        transaction = connection.begin()
        connection.execute(text("UPDATE app_settings SET discovery_concurrency = 1 WHERE id = 1"))
        connection.execute(text("UPDATE app_settings SET discovery_concurrency = 64 WHERE id = 1"))
        transaction.rollback()
    for value in (0, 65):
        with pytest.raises(IntegrityError):
            with migrated.begin() as connection:
                connection.execute(
                    text("UPDATE app_settings SET discovery_concurrency = :value WHERE id = 1"),
                    {"value": value},
                )


def test_detect_concurrency_check_constraint(migrated: Engine):
    with migrated.begin() as connection:
        connection.execute(
            text("INSERT INTO app_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        )
    with migrated.connect() as connection:
        transaction = connection.begin()
        connection.execute(text("UPDATE app_settings SET detect_concurrency = 1 WHERE id = 1"))
        connection.execute(text("UPDATE app_settings SET detect_concurrency = 64 WHERE id = 1"))
        transaction.rollback()
    for value in (0, 65):
        with pytest.raises(IntegrityError):
            with migrated.begin() as connection:
                connection.execute(
                    text("UPDATE app_settings SET detect_concurrency = :value WHERE id = 1"),
                    {"value": value},
                )


def test_api_token_mode_check_constraint(migrated: Engine):
    with migrated.begin() as connection:
        connection.execute(
            text("INSERT INTO app_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        )
        connection.execute(text("UPDATE app_settings SET api_token_mode = 'single' WHERE id = 1"))
        connection.execute(text("UPDATE app_settings SET api_token_mode = 'pool4' WHERE id = 1"))
    with pytest.raises(IntegrityError):
        with migrated.begin() as connection:
            connection.execute(
                text("UPDATE app_settings SET api_token_mode = 'round-robin' WHERE id = 1")
            )


def test_foreign_keys(migrated: Engine):
    inspector = inspect(migrated)
    owner_fk = inspector.get_foreign_keys("repos")[0]
    assert owner_fk["referred_table"] == "owners"
    assert owner_fk["constrained_columns"] == ["owner_id"]
    history_fk = inspector.get_foreign_keys("full_name_history")[0]
    assert history_fk["referred_table"] == "repos"
    assert history_fk["constrained_columns"] == ["repo_id"]
    assert history_fk["options"].get("ondelete") == "CASCADE"


def test_unique_constraints(migrated: Engine):
    inspector = inspect(migrated)
    repos = {tuple(item["column_names"]) for item in inspector.get_unique_constraints("repos")}
    owners = {tuple(item["column_names"]) for item in inspector.get_unique_constraints("owners")}
    assert ("full_name",) in repos
    assert ("login",) in owners


def test_repos_id_is_not_serial_and_generated_ids_are(migrated: Engine):
    assert _columns(migrated, "repos")["id"]["default"] is None
    for table in ("full_name_history", "shards", "audit_log"):
        assert "nextval" in (_columns(migrated, table)["id"]["default"] or "")


def test_citext_extension_installed(migrated: Engine):
    with migrated.connect() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM pg_extension WHERE extname = 'citext'")
        ).scalar()
    assert count == 1


def test_indexes_exist_with_partial_predicates(migrated: Engine):
    defs = _indexdefs(migrated)
    assert set(EXPECTED_INDEXES) <= set(defs)
    assert "repos_topics_gin" not in defs
    for name in ("repos_pushed_idx", "repos_updated_idx", "repos_owner_idx"):
        assert "WHERE (deleted_at IS NULL)" in defs[name]
    assert "stargazers DESC" in defs["repos_stars_idx"]
    assert "WHERE (deleted_at IS NULL)" in defs["repos_stars_idx"]
    assert "(deleted_at) WHERE (deleted_at IS NOT NULL)" in defs["repos_deleted_idx"]
    assert defs["fnh_repo_idx"].endswith("(repo_id, seen_at)")
    assert defs["shards_state_idx"].endswith("(state, tier)")
    assert defs["audit_ts_idx"].endswith("(ts)")
    assert defs["de_run_lifecycle_repo_idx"].endswith("(run_id, rule_lifecycle, repo_id)")
    assert defs["de_run_semantics_repo_idx"].endswith("(run_id, evidence_semantics, repo_id)")
    assert defs["de_run_current_repo_idx"].endswith("(run_id, repo_id) WHERE (is_current IS TRUE)")
    assert defs["de_run_historical_repo_idx"].endswith(
        "(run_id, repo_id) WHERE (is_historical IS TRUE)"
    )
    assert defs["de_run_agent_channel_repo_idx"].endswith("(run_id, agent, channel, repo_id)")
    assert defs["de_run_channel_repo_idx"].endswith("(run_id, channel, repo_id)")
    assert "de_run_agent_idx" not in defs
    assert "de_run_channel_idx" not in defs


def test_storage_parameters(migrated: Engine):
    options = _reloptions(migrated)
    repos = set(options["repos"] or [])
    audit = set(options["audit_log"] or [])
    assert {
        "fillfactor=80",
        "autovacuum_vacuum_scale_factor=0.02",
        "autovacuum_vacuum_insert_scale_factor=0.02",
    } <= repos
    assert {
        "autovacuum_vacuum_scale_factor=0.02",
        "autovacuum_vacuum_insert_scale_factor=0.02",
    } <= audit


def test_model_metadata_indexes_match_contract():
    repos = {index.name for index in Base.metadata.tables["repos"].indexes}
    assert repos == {
        "repos_pushed_idx",
        "repos_updated_idx",
        "repos_stars_idx",
        "repos_owner_idx",
        "repos_deleted_idx",
    }
    assert {index.name for index in Base.metadata.tables["full_name_history"].indexes} == {
        "fnh_repo_idx"
    }
    assert {index.name for index in Base.metadata.tables["shards"].indexes} == {"shards_state_idx"}
    assert {index.name for index in Base.metadata.tables["audit_log"].indexes} == {
        "audit_ts_idx",
        "audit_run_idx",
    }
    predicates = {
        str(index.dialect_options["postgresql"]["where"])
        for index in Base.metadata.tables["repos"].indexes
    }
    assert predicates == {"deleted_at IS NULL", "deleted_at IS NOT NULL"}


def test_guard_refuses_non_test_database():
    with pytest.raises(UnsafeTestDatabase):
        assert_test_database("postgresql+psycopg://gitcorpus:pw@localhost:5432/gitcorpus")
    with pytest.raises(UnsafeTestDatabase):
        assert_test_database("postgresql+psycopg://gitcorpus:pw@localhost:5432/gitcorpus_dev")
    url = "postgresql+psycopg://gitcorpus:pw@localhost:5432/gitcorpus_test"
    assert assert_test_database(url).endswith("/gitcorpus_test")


def test_downgrade_and_upgrade_round_trip(alembic_config, alembic_engine: Engine):
    command.downgrade(alembic_config, "base")
    assert set(inspect(alembic_engine).get_table_names()) == {"alembic_version"}
    command.upgrade(alembic_config, "head")
    assert TABLES <= set(inspect(alembic_engine).get_table_names())


def test_detect_rows_round_trip(migrated: Engine):
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO trace_packs (version, authors, files, branches, labels)"
                " VALUES ('rt-1', '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb)"
            )
        )
        source_id = connection.execute(
            text(
                "INSERT INTO runs (filter_hash, filter_spec, api_version)"
                " VALUES ('rt-find', '{}'::jsonb, '2022-11-28') RETURNING id"
            )
        ).scalar_one()
        detect_id = connection.execute(
            text(
                "INSERT INTO runs (filter_hash, filter_spec, api_version, kind, source_run_id)"
                " VALUES ('rt-detect', '{}'::jsonb, '2022-11-28', 'detect', :src) RETURNING id"
            ),
            {"src": source_id},
        ).scalar_one()
        connection.execute(
            text("INSERT INTO owners (id, login, type) VALUES (901, 'octo', 'User')")
        )
        connection.execute(
            text(
                "INSERT INTO repos (id, node_id, full_name, owner_id, name, visibility)"
                " VALUES (901, 'rt-n1', 'octo/rt', 901, 'rt', 'public')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO detection_evidence"
                " (run_id, repo_id, agent, channel, evidence, pack_version)"
                " VALUES (:run, 901, 'claude', 'file', '{\"path\": \"CLAUDE.md\"}'::jsonb, 'rt-1')"
            ),
            {"run": detect_id},
        )
    assert detect_id != source_id
    with pytest.raises(IntegrityError):
        with migrated.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO detection_evidence"
                    " (run_id, repo_id, agent, channel, evidence, pack_version)"
                    " VALUES (:run, 901, 'claude', 'nope', '{}'::jsonb, 'rt-1')"
                ),
                {"run": detect_id},
            )


def test_lifecycle_evidence_round_trips_without_reinterpreting_old_rows(migrated: Engine):
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO trace_packs"
                " (version, authors, files, branches, labels, schema_version, document)"
                " VALUES ('rt-v2', '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, 2,"
                " CAST(:document AS jsonb))"
                " ON CONFLICT (version) DO NOTHING"
            ),
            {"document": json.dumps({"schema_version": 2, "version": "rt-v2"})},
        )
        source_id = connection.execute(
            text(
                "INSERT INTO runs (filter_hash, filter_spec, api_version)"
                " VALUES ('rt-v2-find', '{}'::jsonb, '2022-11-28') RETURNING id"
            )
        ).scalar_one()
        detect_id = connection.execute(
            text(
                "INSERT INTO runs (filter_hash, filter_spec, api_version, kind, source_run_id)"
                " VALUES ('rt-v2-detect', '{}'::jsonb, '2022-11-28', 'detect', :src)"
                " RETURNING id"
            ),
            {"src": source_id},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO owners (id, login, type) VALUES (902, 'lifecycle-octo', 'User')"
                " ON CONFLICT (id) DO NOTHING"
            )
        )
        connection.execute(
            text(
                "INSERT INTO repos (id, node_id, full_name, owner_id, name, visibility)"
                " VALUES (902, 'rt-v2-n1', 'octo/rt-v2', 902, 'rt-v2', 'public')"
                " ON CONFLICT (id) DO NOTHING"
            )
        )
        connection.execute(
            text(
                "INSERT INTO detection_evidence"
                " (run_id, repo_id, agent, channel, evidence, pack_version, family_id,"
                " family_name, observed_as, variant, rule_id, rule_lifecycle,"
                " evidence_semantics, forge, role, confidence, provenance_ref, is_current,"
                " is_historical, metric_eligibility, explanatory_note)"
                " VALUES (:run, 902, 'Herder', 'hidden_ref',"
                " CAST(:evidence AS jsonb), 'rt-v2', 'herder', 'Herder',"
                " 'Herder', NULL, 'herder.checkpoint-ref', 'recovery-only',"
                " 'recovery_checkpoint', 'local', 'checkpoint_ref', 'strong', 'source@pin',"
                " true, false, CAST(:eligibility AS jsonb),"
                " 'checkpoint evidence')"
            ),
            {
                "run": detect_id,
                "evidence": json.dumps({"ref": "refs/herder/a/b"}),
                "eligibility": json.dumps({"current_commit_ratio": False}),
            },
        )
    with migrated.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT family_id, rule_id, channel, evidence_semantics, forge, role,"
                    " is_current, is_historical, metric_eligibility, explanatory_note"
                    " FROM detection_evidence WHERE run_id = :run"
                ),
                {"run": detect_id},
            )
            .mappings()
            .one()
        )
        legacy = connection.execute(
            text(
                "SELECT family_id, rule_id, metric_eligibility FROM detection_evidence"
                " WHERE pack_version = 'rt-1' LIMIT 1"
            )
        ).one()
    assert row["family_id"] == "herder"
    assert row["rule_id"] == "herder.checkpoint-ref"
    assert row["channel"] == "hidden_ref"
    assert row["evidence_semantics"] == "recovery_checkpoint"
    assert row["forge"] == "local"
    assert row["role"] == "checkpoint_ref"
    assert row["is_current"] is True and row["is_historical"] is False
    assert row["metric_eligibility"] == {"current_commit_ratio": False}
    assert row["explanatory_note"] == "checkpoint evidence"
    assert legacy == (None, None, None)


def test_migration_0028_keeps_stored_mode(alembic_config, alembic_engine: Engine):
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, "0027")
    with alembic_engine.begin() as connection:
        connection.execute(text("INSERT INTO app_settings (id) VALUES (1) ON CONFLICT DO NOTHING"))
        connection.execute(text("UPDATE app_settings SET detect_token_mode = 'pool4' WHERE id = 1"))
    command.upgrade(alembic_config, "0028")
    with alembic_engine.connect() as connection:
        assert connection.scalar(text("SELECT api_token_mode FROM app_settings")) == "pool4"
    command.downgrade(alembic_config, "0027")
    with alembic_engine.connect() as connection:
        assert connection.scalar(text("SELECT detect_token_mode FROM app_settings")) == "pool4"
    command.upgrade(alembic_config, "head")
