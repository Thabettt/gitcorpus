from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.engine import Engine

from serve.pages import _elapsed_seconds, _format_span, _stamp, _templates
from store.models import Runs


def register_compare(
    app: FastAPI,
    *,
    engine_factory: Callable[[], Engine] | None = None,
) -> None:
    @app.get("/compare", response_class=HTMLResponse)
    def compare_page(request: Request):
        return _templates.TemplateResponse(
            request,
            "compare.html",
            {"csrf_token": request.state.csrf_token},
        )

    @app.get("/compare/runs")
    def compare_runs_list(request: Request):
        if engine_factory is None:
            return JSONResponse({"runs": []})
        engine = engine_factory()
        with engine.connect() as connection:
            numbers: dict[int, int] = {}
            counter = 0
            for row in connection.execute(
                select(Runs.id).where(Runs.kind == "detect").order_by(Runs.id)
            ):
                counter += 1
                numbers[int(row[0])] = counter
            rows = list(
                connection.execute(
                    select(Runs)
                    .where(Runs.kind == "detect", Runs.status.in_(("done", "partial")))
                    .order_by(Runs.id.desc())
                    .limit(200)
                ).mappings()
            )
        payload = []
        for row in rows:
            summary = row["result_summary"] or {}
            repos_with_signal = summary.get("repos_with_signal")
            agents = summary.get("agents") or []
            payload.append(
                {
                    "id": int(row["id"]),
                    "number": numbers.get(int(row["id"])),
                    "source_run_id": row["source_run_id"],
                    "finished_at": _stamp(
                        row["finished_at"] or row["started_at"] or row["created_at"]
                    ),
                    "duration": _format_span(_elapsed_seconds(row)) or "",
                    "repos_with_signal": repos_with_signal,
                    "agent_count": len(agents) if isinstance(agents, list) else None,
                }
            )
        return JSONResponse({"runs": payload})
