from __future__ import annotations

import hashlib
import io
import json
import re

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select

from serve.app import create_app
from serve.repo_import import parse_repo_csv, select_import_sample
from store.models import RunItem, Runs


@pytest.fixture(scope="module", autouse=True)
def schema(alembic_config):
    command.upgrade(alembic_config, "head")


@pytest.fixture()
def client_and_engine(clean_db):
    engine = clean_db()
    client = TestClient(
        create_app(engine=engine, redis_ping=lambda: True, token_present=lambda: False)
    )
    return client, engine


def csrf(client):
    response = client.get("/detections/new")
    assert response.status_code == 200
    return re.search(r'name="csrf" value="([^"]+)"', response.text)[1]


def test_import_page_provides_accessible_slider_and_count_preview(client_and_engine):
    client, _ = client_and_engine
    response = client.get("/detections/new")
    assert 'id="detect-sample-range" type="range"' in response.text
    assert 'id="detect-sample-size" type="number" name="sample_size"' in response.text
    assert 'src="/static/detect-import.js"' in response.text
    assert "Usable unique repositories" in response.text


def test_preview_counts_records_without_creating_runs(client_and_engine):
    client, engine = client_and_engine
    raw = (
        b'repo,evidence\nowner/one,"first\nsecond"\n'
        b"OWNER/ONE,duplicate\nbad,invalid\nowner/two,ok\n"
    )
    response = client.post(
        "/api/detections/import/preview",
        data={"csrf": csrf(client)},
        files={"import_file": ("input.csv", io.BytesIO(raw), "text/csv")},
    )
    assert response.status_code == 200
    assert response.json() == {"total_records": 4, "usable_records": 2, "skipped_records": 2}
    with engine.connect() as conn:
        assert list(conn.scalars(select(Runs.id))) == []


def test_large_preview_is_not_blocked_by_the_json_body_limit(client_and_engine):
    client, _ = client_and_engine
    raw = "repo,evidence\nowner/one," + "x" * (1024 * 1024 + 100) + "\n"
    response = client.post(
        "/api/detections/import/preview",
        data={"csrf": csrf(client)},
        files={"import_file": ("large.csv", raw, "text/csv")},
    )
    assert response.status_code == 200
    assert response.json()["total_records"] == response.json()["usable_records"] == 1


def test_json_preview_counts_skipped_and_duplicate_items(client_and_engine):
    client, _ = client_and_engine
    raw = json.dumps(
        {"items": [{"repo": "owner/one"}, {"repo": "OWNER/ONE"}, "invalid", {"repo": "owner/two"}]}
    )
    response = client.post(
        "/api/detections/import/preview",
        data={"csrf": csrf(client)},
        files={"import_file": ("repos.json", raw, "application/json")},
    )
    assert response.status_code == 200
    assert response.json() == {"total_records": 4, "usable_records": 2, "skipped_records": 2}


def test_import_freezes_only_the_selected_random_repositories(client_and_engine):
    client, engine = client_and_engine
    raw = ("repo,stars\n" + "".join(f"owner/repo{i},{i + 1}\n" for i in range(100))).encode()
    response = client.post(
        "/detections/new",
        data={"csrf": csrf(client), "sample_size": "10"},
        files={"import_file": ("input.csv", raw, "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    run_id = int(response.headers["location"].rsplit("/", 1)[1])
    with engine.connect() as conn:
        run = conn.execute(select(Runs).where(Runs.id == run_id)).mappings().one()
        names = set(conn.scalars(select(RunItem.full_name).where(RunItem.run_id == run_id)))
    metadata = run["filter_spec"]["import"]
    assert metadata["total_records"] == metadata["usable_repos"] == 100
    assert metadata["rows"] == run["fetched"] == run["total_count"] == len(names) == 10
    assert metadata["source_sha256"] == hashlib.sha256(raw).hexdigest()
    replay, _ = select_import_sample(parse_repo_csv(raw), "10", seed=metadata["sampling"]["seed"])
    assert names == {r.full_name for r in replay.rows}
    assert names != {f"owner/repo{i}" for i in range(10)}
    options = client.get(response.headers["location"])
    assert options.status_code == 200
    assert "random sample of 10 out of 100" in options.text
    assert 'placeholder="All 10"' in options.text
    with engine.connect() as conn:
        assert list(conn.scalars(select(Runs.kind))) == ["find"]


@pytest.mark.parametrize("size", ["0", "-1", "3", "1.5", "wrong"])
def test_invalid_sample_never_creates_an_import(client_and_engine, size):
    client, engine = client_and_engine
    response = client.post(
        "/detections/new",
        data={"csrf": csrf(client), "sample_size": size},
        files={"import_file": ("input.csv", "repo\nowner/one\nowner/two\n", "text/csv")},
    )
    assert response.status_code == 400
    assert "sample size" in response.text
    with engine.connect() as conn:
        assert list(conn.scalars(select(Runs.id))) == []


def test_no_javascript_default_imports_the_complete_usable_list(client_and_engine):
    client, engine = client_and_engine
    response = client.post(
        "/detections/new",
        data={"csrf": csrf(client)},
        files={"import_file": ("input.csv", "repo\nowner/one\nowner/two\n", "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    run_id = int(response.headers["location"].rsplit("/", 1)[1])
    with engine.connect() as conn:
        spec = conn.scalar(select(Runs.filter_spec).where(Runs.id == run_id))
    assert spec["import"]["rows"] == 2
    assert spec["import"]["sampling"]["method"] == "all"


def test_preview_rejects_missing_csrf_and_invalid_files(client_and_engine):
    client, _ = client_and_engine
    assert (
        client.post(
            "/api/detections/import/preview",
            files={"import_file": ("input.csv", "repo\nowner/one\n", "text/csv")},
        ).status_code
        == 403
    )
    response = client.post(
        "/api/detections/import/preview",
        data={"csrf": csrf(client)},
        files={"import_file": ("bad.csv", "stars\n1\n", "text/csv")},
    )
    assert response.status_code == 400
    assert "repo" in response.json()["error"]
