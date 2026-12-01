from __future__ import annotations

import re

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine

from lib.gh_client import API_VERSION
from serve.app import create_app
from serve.executor import RunPayload, RunPayloadItem, create_run, execute_run
from serve.guide import build_checklist

FILTER = {"gitcorpus_filter": 1, "q": "language:rust"}
SECTIONS = (
    "overview",
    "quick-start",
    "setup",
    "search",
    "library",
    "corpus",
    "detect",
    "analysis",
    "compare",
    "system",
    "reading",
    "first-detection",
    "faq",
    "glossary",
    "shortcuts",
)


@pytest.fixture(scope="module", autouse=True)
def schema(alembic_config):
    command.upgrade(alembic_config, "head")


@pytest.fixture()
def clean(clean_db):
    return clean_db(
        owners=[{"id": 1, "login": "octo", "type": "User"}],
        repos=[
            {
                "id": 1,
                "node_id": "R_1",
                "full_name": "octo/r1",
                "owner_id": 1,
                "name": "r1",
                "visibility": "public",
            }
        ],
    )


def make_client(engine, tmp_path, *, token: bool = True) -> TestClient:
    application = create_app(
        engine=engine,
        runs_root=str(tmp_path / "runs"),
        clone_root=str(tmp_path / "clones"),
        redis_ping=lambda: True,
        token_present=lambda: token,
    )
    return TestClient(application, raise_server_exceptions=False, follow_redirects=False)


def seed_finished_search(engine: Engine, tmp_path) -> int:
    run_id = create_run(engine, FILTER, api_version=API_VERSION)
    item = RunPayloadItem(
        repo_id=1,
        full_name="octo/r1",
        stargazers=10,
        pushed_at="2026-01-01T00:00:00Z",
        archived=False,
        language="Rust",
        license_spdx="MIT",
        country_iso="DE",
        geo_confidence="name",
        virtuals={},
    )
    payload = RunPayload(total_count=1, fetched=1, items=[item])
    execute_run(engine, run_id, runner=lambda _rid, _spec: payload, runs_root=str(tmp_path))
    return run_id


def step_state(html: str, key: str) -> str:
    match = re.search(rf'data-step="{key}" data-state="(\w+)"', html)
    assert match, f"missing checklist step {key}"
    return match.group(1)


def test_guide_renders_every_section_and_is_in_the_nav(clean, tmp_path):
    response = make_client(clean, tmp_path).get("/guide")
    assert response.status_code == 200
    html = response.text
    assert "<title>Guide · gitcorpus</title>" in html
    assert 'href="/guide" aria-current="page">Guide</a>' in html
    for section in SECTIONS:
        assert f'id="{section}"' in html
        assert f'href="#{section}"' in html


def test_guide_link_shows_on_every_page_without_marking_it_current(clean, tmp_path):
    html = make_client(clean, tmp_path).get("/").text
    assert '<a href="/guide">Guide</a>' in html


def test_checklist_starts_empty_on_a_fresh_machine(clean, tmp_path):
    html = make_client(clean, tmp_path, token=False).get("/guide").text
    for key in ("token", "search", "corpus", "detection", "analysis"):
        assert step_state(html, key) == "todo"
    assert "0 of 5 done" in html
    # The first unfinished step is the one to do next.
    assert 'class="button primary guide-step-action" href="#setup"' in html


def test_checklist_ticks_off_token_and_first_search(clean, tmp_path):
    seed_finished_search(clean, tmp_path)
    html = make_client(clean, tmp_path, token=True).get("/guide").text
    assert step_state(html, "token") == "done"
    assert step_state(html, "search") == "done"
    assert step_state(html, "corpus") == "todo"
    assert "2 of 5 done" in html
    assert 'class="button primary guide-step-action" href="/runs"' in html


class BrokenEngine:
    def connect(self):
        raise RuntimeError("database is down")


def test_guide_still_renders_when_the_database_is_down(tmp_path):
    html = make_client(BrokenEngine(), tmp_path).get("/guide").text
    assert "The database did not answer" in html
    assert step_state(html, "token") == "done"
    assert step_state(html, "search") == "unknown"
    assert "of 5 done" not in html


def test_build_checklist_maps_progress_to_steps():
    steps = build_checklist(True, {"search": True, "corpus": False, "detection": True})
    assert [(step.key, step.done) for step in steps] == [
        ("token", True),
        ("search", True),
        ("corpus", False),
        ("detection", True),
        ("analysis", True),
    ]
    unknown = build_checklist(False, None)
    assert [step.done for step in unknown] == [False, None, None, None, None]
