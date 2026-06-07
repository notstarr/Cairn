"""Report generation endpoints with background LLM generation and caching."""

from __future__ import annotations

import threading
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse, JSONResponse

from cairn.server.db import get_conn
from cairn.server.report import collect_project_data, generate_llm_report, render_template_report

router = APIRouter(tags=["report"])


@router.get("/projects/{project_id}/report", response_class=PlainTextResponse)
def get_report(
    project_id: str,
    mode: str = Query(default="template", description="template or llm"),
):
    """Generate template report instantly, or return cached LLM report."""
    data = collect_project_data(project_id)
    if not data:
        raise HTTPException(status_code=404, detail="Project not found")

    if mode == "llm":
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, content FROM report_cache WHERE project_id = ? AND mode = 'llm'",
                (project_id,),
            ).fetchone()
        if not row or row["status"] != "done":
            raise HTTPException(status_code=404, detail="No cached LLM report. Use POST to generate.")
        return PlainTextResponse(row["content"], media_type="text/markdown; charset=utf-8")

    content = render_template_report(data)
    return PlainTextResponse(content, media_type="text/markdown; charset=utf-8")


@router.get("/projects/{project_id}/report/status")
def get_report_status(project_id: str):
    """Get the status of cached LLM report for a project."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT status, content, error, created_at FROM report_cache WHERE project_id = ? AND mode = 'llm'",
            (project_id,),
        ).fetchone()
    if not row:
        return JSONResponse({"status": "none"})
    result = {"status": row["status"], "created_at": row["created_at"]}
    if row["status"] == "done":
        result["content"] = row["content"]
    elif row["status"] == "error":
        result["error"] = row["error"]
    return JSONResponse(result)


@router.post("/projects/{project_id}/report/generate")
def trigger_report_generation(project_id: str):
    """Start background LLM report generation."""
    data = collect_project_data(project_id)
    if not data:
        raise HTTPException(status_code=404, detail="Project not found")

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with get_conn() as conn:
        row = conn.execute(
            "SELECT status FROM report_cache WHERE project_id = ? AND mode = 'llm'",
            (project_id,),
        ).fetchone()
        if row and row["status"] == "generating":
            return JSONResponse({"status": "generating", "message": "Already generating"})

        conn.execute(
            """INSERT INTO report_cache (project_id, mode, status, content, error, created_at)
               VALUES (?, 'llm', 'generating', '', '', ?)
               ON CONFLICT(project_id, mode)
               DO UPDATE SET status='generating', content='', error='', created_at=?""",
            (project_id, now, now),
        )

    thread = threading.Thread(target=_generate_in_background, args=(project_id, data), daemon=True)
    thread.start()

    return JSONResponse({"status": "generating"})


def _generate_in_background(project_id: str, data: dict):
    """Background worker that generates the LLM report and caches it."""
    try:
        content = generate_llm_report(data)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with get_conn() as conn:
            conn.execute(
                """UPDATE report_cache SET status='done', content=?, error='', created_at=?
                   WHERE project_id=? AND mode='llm'""",
                (content, now, project_id),
            )
    except Exception as exc:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with get_conn() as conn:
            conn.execute(
                """UPDATE report_cache SET status='error', error=?, created_at=?
                   WHERE project_id=? AND mode='llm'""",
                (str(exc)[:500], now, project_id),
            )
