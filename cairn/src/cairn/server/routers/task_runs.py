from fastapi import APIRouter, Query

from cairn.server.db import get_conn
from cairn.server.models import ReportTaskRunRequest, TaskRunRow, TaskRunStats, WorkerRunSummary
from cairn.server.services import get_project_or_404, utcnow

router = APIRouter(tags=["task-runs"])


@router.post(
    "/projects/{project_id}/task-runs",
    status_code=201,
)
def report_task_run(project_id: str, body: ReportTaskRunRequest):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        now = utcnow()
        conn.execute(
            "INSERT INTO task_runs (project_id, task_type, worker, worker_type, intent_id, outcome, duration_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                project_id,
                body.task_type,
                body.worker,
                body.worker_type,
                body.intent_id,
                body.outcome,
                body.duration_ms,
                now,
            ),
        )
    return {"status": "ok"}


@router.get(
    "/projects/{project_id}/task-runs",
    response_model=list[TaskRunRow],
)
def get_task_runs(
    project_id: str,
    task_type: str | None = None,
    worker: str | None = None,
    outcome: str | None = None,
    limit: int = Query(default=200, le=1000),
    offset: int = Query(default=0, ge=0),
):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        clauses = ["project_id = ?"]
        params: list[str | int] = [project_id]
        if task_type:
            clauses.append("task_type = ?")
            params.append(task_type)
        if worker:
            clauses.append("worker = ?")
            params.append(worker)
        if outcome:
            clauses.append("outcome = ?")
            params.append(outcome)
        where = " AND ".join(clauses)
        params.extend([limit, offset])
        rows = conn.execute(
            f"SELECT id, project_id, task_type, worker, worker_type, intent_id, outcome, duration_ms, created_at FROM task_runs WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            params,
        ).fetchall()
        return [
            TaskRunRow(
                id=r[0],
                project_id=r[1],
                task_type=r[2],
                worker=r[3],
                worker_type=r[4],
                intent_id=r[5],
                outcome=r[6],
                duration_ms=r[7],
                created_at=r[8],
            )
            for r in rows
        ]


@router.get(
    "/projects/{project_id}/task-runs/stats",
    response_model=TaskRunStats,
)
def get_task_run_stats(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        total = conn.execute(
            "SELECT COUNT(*) FROM task_runs WHERE project_id = ?",
            (project_id,),
        ).fetchone()[0]
        outcome_rows = conn.execute(
            "SELECT outcome, COUNT(*) FROM task_runs WHERE project_id = ? GROUP BY outcome ORDER BY COUNT(*) DESC",
            (project_id,),
        ).fetchall()
        worker_rows = conn.execute(
            "SELECT worker, COUNT(*) FROM task_runs WHERE project_id = ? GROUP BY worker ORDER BY COUNT(*) DESC",
            (project_id,),
        ).fetchall()
        task_rows = conn.execute(
            "SELECT task_type, COUNT(*) FROM task_runs WHERE project_id = ? GROUP BY task_type ORDER BY COUNT(*) DESC",
            (project_id,),
        ).fetchall()
        return TaskRunStats(
            total=total,
            by_outcome={r[0]: r[1] for r in outcome_rows},
            by_worker={r[0]: r[1] for r in worker_rows},
            by_task_type={r[0]: r[1] for r in task_rows},
        )


@router.get(
    "/projects/{project_id}/task-runs/worker-summary",
    response_model=list[WorkerRunSummary],
)
def get_worker_run_summary(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        rows = conn.execute(
            """
            SELECT
                worker,
                worker_type,
                COUNT(*) AS total,
                SUM(CASE WHEN outcome = 'success' THEN 1 ELSE 0 END) AS success,
                SUM(CASE WHEN outcome = 'timeout' THEN 1 ELSE 0 END) AS timeout,
                SUM(CASE WHEN outcome = 'rejected' THEN 1 ELSE 0 END) AS rejected,
                SUM(CASE WHEN outcome IN ('failed', 'unhealthy', 'crashed') THEN 1 ELSE 0 END) AS failed
            FROM task_runs
            WHERE project_id = ?
            GROUP BY worker, worker_type
            ORDER BY total DESC, worker ASC
            """,
            (project_id,),
        ).fetchall()
        result: list[WorkerRunSummary] = []
        for row in rows:
            total = int(row[2] or 0)
            success = int(row[3] or 0)
            timeout = int(row[4] or 0)
            rejected = int(row[5] or 0)
            failed = int(row[6] or 0)
            denom = total if total > 0 else 1
            result.append(
                WorkerRunSummary(
                    worker=row[0],
                    worker_type=row[1],
                    total=total,
                    success=success,
                    timeout=timeout,
                    rejected=rejected,
                    failed=failed,
                    success_rate=round(success / denom, 4),
                    timeout_rate=round(timeout / denom, 4),
                    rejected_rate=round(rejected / denom, 4),
                ),
            )
        return result
