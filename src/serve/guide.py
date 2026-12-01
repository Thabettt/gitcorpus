"""The Guide page: how to use gitcorpus, with a quick-start checklist that
ticks itself off from what this machine has already done."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import exists, select
from sqlalchemy.engine import Engine
from starlette.concurrency import run_in_threadpool

from serve.pages import _templates
from store.models import Corpus, Runs

FINISHED = ("done", "partial")


@dataclass(frozen=True)
class ChecklistStep:
    key: str
    title: str
    detail: str
    href: str
    action: str
    done: bool | None  # None = could not check (database unavailable)


def _progress(engine: Engine) -> dict[str, bool]:
    def any_row(statement) -> bool:
        return bool(connection.scalar(select(exists(statement))))

    with engine.connect() as connection:
        return {
            "search": any_row(
                select(Runs.id).where(Runs.kind == "find", Runs.status.in_(FINISHED))
            ),
            "corpus": any_row(select(Corpus.id)),
            "detection": any_row(
                select(Runs.id).where(Runs.kind == "detect", Runs.status.in_(FINISHED))
            ),
        }


def build_checklist(
    token_present: bool, progress: dict[str, bool] | None
) -> tuple[ChecklistStep, ...]:
    def state(key: str) -> bool | None:
        return None if progress is None else progress[key]

    return (
        ChecklistStep(
            "token",
            "Connect a GitHub token",
            "Every search and API detection runs on your token’s hourly allowance.",
            "#setup",
            "How to connect",
            token_present,
        ),
        ChecklistStep(
            "search",
            "Finish your first search",
            "Describe the repos you want; gitcorpus finds them live and freezes the results.",
            "/find",
            "New search",
            state("search"),
        ),
        ChecklistStep(
            "corpus",
            "Freeze a corpus (optional)",
            "Name a finished search you will build a study on.",
            "/runs",
            "Pick a search",
            state("corpus"),
        ),
        ChecklistStep(
            "detection",
            "Finish a detection",
            "Scan a search’s repos for signs of AI coding agents.",
            "/detections/new",
            "New detection",
            state("detection"),
        ),
        ChecklistStep(
            "analysis",
            "Open its analysis",
            "Adoption by agent, country, size, stars and time — computed locally.",
            "/analysis",
            "Go to Analysis",
            state("detection"),
        ),
    )


def register_guide(
    app: FastAPI,
    *,
    engine_factory: Callable[[], Engine],
    health_snapshot: Callable[[], dict[str, bool]],
) -> None:
    @app.get("/guide", response_class=HTMLResponse)
    async def guide_page(request: Request):
        health = await run_in_threadpool(health_snapshot)
        try:
            progress = await run_in_threadpool(_progress, engine_factory())
        except Exception:
            progress = None
        steps = build_checklist(bool(health.get("github_token_present")), progress)
        return _templates.TemplateResponse(
            request,
            "guide.html",
            {
                "steps": steps,
                "steps_done": sum(1 for step in steps if step.done),
                "progress_known": progress is not None,
                "csrf_token": request.state.csrf_token,
            },
        )
