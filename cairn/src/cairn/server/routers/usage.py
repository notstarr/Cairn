from fastapi import APIRouter

from cairn.server.db import get_conn
from cairn.server.models import ReportUsageRequest, ProjectUsageSummary, WorkerUsage
from cairn.server.services import get_project_or_404, utcnow

router = APIRouter(tags=["usage"])


@router.post(
    "/projects/{project_id}/usage",
    status_code=201,
)
def report_usage(project_id: str, body: ReportUsageRequest):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        now = utcnow()
        conn.execute(
            "INSERT INTO task_usage (project_id, task_type, worker, intent_id, input_tokens, output_tokens, duration_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                project_id,
                body.task_type,
                body.worker,
                body.intent_id,
                body.input_tokens,
                body.output_tokens,
                body.duration_ms,
                now,
            ),
        )
    return {"status": "ok"}


@router.get(
    "/projects/{project_id}/usage",
    response_model=ProjectUsageSummary,
)
def get_usage(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)

        totals = conn.execute(
            "SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0), COALESCE(SUM(duration_ms), 0), COUNT(*) FROM task_usage WHERE project_id = ?",
            (project_id,),
        ).fetchone()

        by_worker_rows = conn.execute(
            "SELECT worker, SUM(input_tokens), SUM(output_tokens), SUM(duration_ms), COUNT(*) FROM task_usage WHERE project_id = ? GROUP BY worker ORDER BY SUM(input_tokens) + SUM(output_tokens) DESC",
            (project_id,),
        ).fetchall()

        by_worker = [
            WorkerUsage(
                worker=row[0],
                input_tokens=row[1],
                output_tokens=row[2],
                duration_ms=row[3],
                task_count=row[4],
            )
            for row in by_worker_rows
        ]

        return ProjectUsageSummary(
            project_id=project_id,
            total_input_tokens=totals[0],
            total_output_tokens=totals[1],
            total_tokens=totals[0] + totals[1],
            total_duration_ms=totals[2],
            task_count=totals[3],
            by_worker=by_worker,
        )


@router.get("/usage/summary")
def get_all_usage():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT project_id, SUM(input_tokens), SUM(output_tokens), SUM(duration_ms), COUNT(*) FROM task_usage GROUP BY project_id ORDER BY SUM(input_tokens) + SUM(output_tokens) DESC",
        ).fetchall()

        return [
            {
                "project_id": row[0],
                "total_input_tokens": row[1],
                "total_output_tokens": row[2],
                "total_tokens": row[1] + row[2],
                "total_duration_ms": row[3],
                "task_count": row[4],
            }
            for row in rows
        ]
