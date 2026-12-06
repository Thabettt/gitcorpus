from __future__ import annotations

import re

import fakeredis
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from serve.app import create_app
from store.settings import RunSettings, load_run_settings, update_run_settings


@pytest.fixture(scope="module", autouse=True)
def schema(alembic_config):
    command.upgrade(alembic_config, "head")


@pytest.fixture()
def clean(clean_db):
    return clean_db(
        owners=[
            {
                "id": 1,
                "login": "octo",
                "type": "User",
                "location_raw": "Berlin, Germany",
                "country_iso": "DE",
                "geo_confidence": "name",
            }
        ],
        repos=[
            {
                "id": 1296269,
                "node_id": "R_1296269",
                "full_name": "octo/hello",
                "owner_id": 1,
                "name": "hello",
                "visibility": "public",
                "description": "My first repo",
                "language": "Ruby",
                "license_spdx": "MIT",
                "topics": ["octocat"],
                "stargazers": 80,
                "forks_count": 9,
                "open_issues": 0,
                "pushed_at": "2011-01-26T19:06:43Z",
            }
        ],
    )


def make_client(
    engine,
    *,
    redis_ping=None,
    token_present=None,
    runs_root="runs",
) -> TestClient:
    application = create_app(
        engine=engine,
        runs_root=str(runs_root),
        redis_ping=redis_ping,
        token_present=token_present,
    )
    return TestClient(application, raise_server_exceptions=False)


def healthy_client(engine: Engine, tmp_path, monkeypatch, **overrides) -> TestClient:
    monkeypatch.setenv("GITHUB_TOKEN", "super-secret-token-value")
    monkeypatch.delenv("GITHUB_TOKENS", raising=False)
    options = {
        "redis_ping": fakeredis.FakeRedis().ping,
        "token_present": lambda: True,
        "runs_root": tmp_path,
    }
    options.update(overrides)
    return make_client(engine, **options)


def csrf_token(client) -> str:
    response = client.get("/")
    marker = 'name="csrf-token" content="'
    start = response.text.index(marker) + len(marker)
    return response.text[start : response.text.index('"', start)]


def valid_form(**overrides: str) -> dict[str, str]:
    data = {
        "max_shards": "50",
        "max_candidates": "5000",
        "max_hydrate": "4000",
        "max_enrich": "1000",
        "request_deadline_seconds": "7200",
        "graphql_batch": "on",
        "graphql_batch_size": "10",
        "adaptive": "on",
        "limiter_max_concurrent": "4",
        "discovery_concurrency": "32",
        "detect_concurrency": "32",
        "api_token_mode": "single",
    }
    data.update(overrides)
    return data


def test_settings_page_renders_current_values(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    response = client.get("/settings")
    assert response.status_code == 200
    assert "max_hydrate" in response.text
    assert "limiter_max_concurrent" in response.text
    assert "discovery_concurrency" in response.text
    assert "detect_concurrency" in response.text
    assert 'name="adaptive"' in response.text
    assert "Discovery workers" in response.text
    assert "Detection workers" in response.text
    assert 'name="api_token_mode"' in response.text
    assert "Single token" in response.text
    assert "Four-account pool" in response.text
    assert "1 token configured" in response.text
    assert "Run limits for new searches" in response.text
    assert "Part of System" in response.text
    assert "Search breadth (slices)" in response.text
    assert "Repos to save details for" in response.text
    assert "safety limits" in response.text
    assert re.search(r"keep well under GitHub’s ceiling", response.text, re.IGNORECASE)
    assert 'href="/system" aria-current="page"' in response.text


def test_settings_page_never_renders_the_token(clean, tmp_path, monkeypatch):
    # healthy_client sets GITHUB_TOKEN=super-secret-token-value
    client = healthy_client(clean, tmp_path, monkeypatch)
    response = client.get("/settings")
    assert "super-secret-token-value" not in response.text


def test_settings_page_names_the_credential_source_and_count(clean, tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKENS", "one,two,three,four")
    monkeypatch.setenv("GITHUB_TOKEN", "shadowed-single-token")
    client = make_client(
        clean,
        redis_ping=fakeredis.FakeRedis().ping,
        runs_root=tmp_path,
    )
    body = client.get("/settings").text
    assert "4 tokens configured" in body
    assert "via <code>GITHUB_TOKENS</code>" in body
    assert "Ready · 4 of 4" in body
    assert "shadowed-single-token" not in body


def test_pool4_with_only_single_token_explains_the_source(clean, tmp_path, monkeypatch):
    update_run_settings(clean, {"api_token_mode": "pool4"})
    monkeypatch.setenv("GITHUB_TOKEN", "super-secret-token-value")
    monkeypatch.delenv("GITHUB_TOKENS", raising=False)
    client = make_client(
        clean,
        redis_ping=fakeredis.FakeRedis().ping,
        runs_root=tmp_path,
    )
    body = client.get("/settings").text
    assert "via <code>GITHUB_TOKEN</code>" in body
    assert "Unavailable · 1 of 4" in body
    assert "only sees a single <code>GITHUB_TOKEN</code>" in body
    assert "super-secret-token-value" not in body


def test_environment_pinned_mode_explains_why_controls_are_disabled(clean, tmp_path, monkeypatch):
    monkeypatch.setenv("GITCORPUS_API_TOKEN_MODE", "pool4")
    monkeypatch.setenv("GITHUB_TOKENS", "one,two,three,four")
    client = make_client(
        clean,
        redis_ping=fakeredis.FakeRedis().ping,
        runs_root=tmp_path,
    )
    body = client.get("/settings").text
    assert "locked by <code>GITCORPUS_API_TOKEN_MODE</code>" in body
    assert "Remove that environment" in body
    assert re.search(r'name="api_token_mode" value="single"\s+\s*disabled', body)
    assert re.search(r'name="api_token_mode" value="pool4"\s+checked\s+disabled', body)


def test_post_saves_values_and_redirects(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data=valid_form(discovery_concurrency="48", detect_concurrency="64"),
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings?saved=1"
    saved = load_run_settings(clean)
    assert saved.max_shards == 50
    assert saved.max_hydrate == 4000
    assert saved.adaptive is True
    assert saved.limiter_max_concurrent == 4
    assert saved.discovery_concurrency == 48
    assert saved.detect_concurrency == 64
    assert saved.api_token_mode == "single"


def test_four_account_mode_requires_exactly_four_configured_tokens(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data=valid_form(api_token_mode="pool4"),
        headers={"x-csrf-token": token},
    )
    assert response.status_code == 400
    assert "exactly four" in response.text
    assert "found 1" in response.text
    assert load_run_settings(clean).api_token_mode == "single"


def test_four_account_mode_saves_when_four_tokens_exist(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    monkeypatch.setenv("GITHUB_TOKENS", "one,two,three,four")
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data=valid_form(api_token_mode="pool4"),
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert load_run_settings(clean).api_token_mode == "pool4"
    body = client.get("/settings").text
    assert "4 tokens configured" in body
    assert "Ready · 4 of 4" in body


def test_single_mode_uses_first_token_even_when_four_are_configured(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    monkeypatch.setenv("GITHUB_TOKENS", "one,two,three,four")
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data=valid_form(api_token_mode="single"),
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert load_run_settings(clean).api_token_mode == "single"


def test_unchecked_adaptive_checkbox_saves_false(clean, tmp_path, monkeypatch):
    update_run_settings(clean, {"adaptive": True})
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    data = valid_form()
    data.pop("adaptive")
    response = client.post(
        "/settings",
        data=data,
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert load_run_settings(clean).adaptive is False


def test_pinned_fields_render_read_only_and_are_not_written(clean, tmp_path, monkeypatch):
    monkeypatch.setenv("GITCORPUS_MAX_SHARDS", "3")
    client = healthy_client(clean, tmp_path, monkeypatch)
    response = client.get("/settings")
    assert response.status_code == 200
    assert re.search(r'name="max_shards"[^>]*readonly', response.text)
    assert "set by environment" in response.text
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data=valid_form(max_shards="999"),
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    with clean.connect() as connection:
        stored = connection.scalar(text("SELECT max_shards FROM app_settings WHERE id = 1"))
    assert stored == 10


def test_invalid_settings_are_a_local_400(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data={"max_shards": "0", "graphql_batch_size": "99"},
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "max_shards" in response.text


@pytest.mark.parametrize("value", ["0", "65"])
def test_discovery_concurrency_out_of_range_is_a_local_400(clean, tmp_path, monkeypatch, value):
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data=valid_form(discovery_concurrency=value),
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "discovery_concurrency" in response.text


@pytest.mark.parametrize("value", ["0", "65"])
def test_detect_concurrency_out_of_range_is_a_local_400(clean, tmp_path, monkeypatch, value):
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data=valid_form(detect_concurrency=value),
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "detect_concurrency" in response.text


def test_missing_csrf_is_403(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    response = client.post("/settings", data={"max_shards": "5"}, follow_redirects=False)
    assert response.status_code == 403


def test_save_writes_an_audit_row(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data=valid_form(
            max_shards="10",
            max_candidates="500",
            max_hydrate="200",
            max_enrich="100",
            request_deadline_seconds="3600",
            graphql_batch_size="20",
            limiter_max_concurrent="10",
            discovery_concurrency="32",
            detect_concurrency="32",
        ),
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    with clean.connect() as connection:
        params = connection.scalar(
            text(
                "SELECT params FROM audit_log WHERE token_fp = 'settings' ORDER BY id DESC LIMIT 1"
            )
        )
    assert params["app_settings"]["after"]["max_shards"] == 10
    assert params["app_settings"]["before"]["max_shards"] == 10


def test_record_settings_change_writes_before_and_after(clean):
    from serve.settings import record_settings_change

    record_settings_change(clean, {"max_shards": 10}, {"max_shards": 25})
    with clean.connect() as connection:
        params = connection.scalar(
            text(
                "SELECT params FROM audit_log WHERE token_fp = 'settings' ORDER BY id DESC LIMIT 1"
            )
        )
    assert params["app_settings"] == {
        "before": {"max_shards": 10},
        "after": {"max_shards": 25},
    }


def test_reset_restores_defaults(clean, tmp_path, monkeypatch):
    update_run_settings(clean, {"max_shards": 50, "max_candidates": 5000, "max_hydrate": 4000})
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data={"reset": "1"},
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert load_run_settings(clean) == RunSettings()


def test_pinned_candidates_conflict_with_submitted_hydrate_is_rejected(
    clean, tmp_path, monkeypatch
):
    monkeypatch.setenv("GITCORPUS_MAX_CANDIDATES", "100")
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data=valid_form(max_shards="7", max_candidates="5000", max_hydrate="200"),
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "max_hydrate" in response.text
    with clean.connect() as connection:
        stored = connection.scalar(text("SELECT max_shards FROM app_settings WHERE id = 1"))
        audits = connection.scalar(
            text("SELECT count(*) FROM audit_log WHERE token_fp = 'settings'")
        )
    assert stored == 10
    assert audits == 0


def test_settings_page_shows_every_allowed_range(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    body = client.get("/settings").text
    for needle in ("1–10,000", "1–1,000,000", "60–86,400", "1–50", "1–100", "1–64"):
        assert needle in body


def test_set_to_corpus_build_limits_saves_the_profile(clean, tmp_path, monkeypatch):
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data={"preset": "corpus"},
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert load_run_settings(clean) == RunSettings(
        max_shards=1_000,
        max_candidates=100_000,
        max_hydrate=100_000,
        max_enrich=100_000,
        request_deadline_seconds=86_400,
        graphql_batch=True,
        graphql_batch_size=29,
        adaptive=False,
        limiter_max_concurrent=32,
        discovery_concurrency=32,
        detect_concurrency=64,
    )
    with clean.connect() as connection:
        params = connection.scalar(
            text(
                "SELECT params FROM audit_log WHERE token_fp = 'settings' ORDER BY id DESC LIMIT 1"
            )
        )
    assert params["app_settings"]["after"]["max_shards"] == 1_000


def test_corpus_preset_respects_pinned_fields(clean, tmp_path, monkeypatch):
    monkeypatch.setenv("GITCORPUS_MAX_SHARDS", "3")
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data={"preset": "corpus"},
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    with clean.connect() as connection:
        stored = connection.scalar(text("SELECT max_shards FROM app_settings WHERE id = 1"))
    assert stored == 10
    assert load_run_settings(clean).max_shards == 3


def test_corpus_preset_with_pinned_candidates_conflict_is_rejected(clean, tmp_path, monkeypatch):
    monkeypatch.setenv("GITCORPUS_MAX_CANDIDATES", "100")
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data={"preset": "corpus"},
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "max_hydrate" in response.text


def test_reset_with_pinned_candidates_conflict_is_rejected(clean, tmp_path, monkeypatch):
    monkeypatch.setenv("GITCORPUS_MAX_CANDIDATES", "100")
    client = healthy_client(clean, tmp_path, monkeypatch)
    token = csrf_token(client)
    response = client.post(
        "/settings",
        data={"reset": "1"},
        headers={"x-csrf-token": token},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "max_hydrate" in response.text
    with clean.connect() as connection:
        audits = connection.scalar(
            text("SELECT count(*) FROM audit_log WHERE token_fp = 'settings'")
        )
    assert audits == 0


def test_settings_page_heading_and_scope(clean, tmp_path):
    client = make_client(clean, redis_ping=fakeredis.FakeRedis().ping, runs_root=tmp_path)
    body = client.get("/settings").text
    assert "<h2>GitHub tokens</h2>" in body
    assert "applies to searches and detections" in body


def test_deprecated_env_alias_is_named_on_settings_page(clean, tmp_path, monkeypatch):
    monkeypatch.delenv("GITCORPUS_API_TOKEN_MODE", raising=False)
    monkeypatch.setenv("GITCORPUS_DETECT_TOKEN_MODE", "pool4")
    client = make_client(clean, redis_ping=fakeredis.FakeRedis().ping, runs_root=tmp_path)
    body = client.get("/settings").text
    assert "locked by <code>GITCORPUS_DETECT_TOKEN_MODE</code>" in body
    assert "deprecated" in body


def test_settings_page_offers_the_look_toggle(clean, tmp_path):
    client = make_client(clean, redis_ping=fakeredis.FakeRedis().ping, runs_root=tmp_path)
    body = client.get("/settings").text
    assert 'id="ui-style-section"' in body
    assert 'name="ui_style" value="refined"' in body
    assert 'name="ui_style" value="classic"' in body
    assert body.index('id="ui-style-section"') < body.index('<form'), "not submitted with limits"


def test_every_page_applies_a_saved_look_before_drawing(clean, tmp_path):
    client = make_client(clean, redis_ping=fakeredis.FakeRedis().ping, runs_root=tmp_path)
    head = client.get("/settings").text.split("<body>", 1)[0]
    assert 'localStorage.getItem("gc-style")' in head
    assert 'setAttribute("data-style", "classic")' in head
