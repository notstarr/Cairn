from fastapi import APIRouter, Query

from cairn.server.db import get_conn
from cairn.server.models import ActionRow, ActionStats, ReportActionsRequest
from cairn.server.services import get_project_or_404, utcnow

router = APIRouter(tags=["actions"])


@router.post(
    "/projects/{project_id}/actions",
    status_code=201,
)
def report_actions(project_id: str, body: ReportActionsRequest):
    if not body.actions:
        return {"status": "ok", "count": 0}
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        now = utcnow()
        intent_id = body.intent_id or ""
        rows = [
            (
                project_id,
                intent_id,
                body.worker,
                a.tool,
                a.input[:4096],
                a.output[:4096],
                a.exit_code,
                a.action_key,
                now,
            )
            for a in body.actions
        ]
        conn.executemany(
            "INSERT OR IGNORE INTO task_actions (project_id, intent_id, worker, tool, input, output, exit_code, action_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.executemany(
            """
            UPDATE task_actions
            SET
                tool = CASE
                    WHEN ? IS NOT NULL AND ? != '' THEN ?
                    ELSE tool
                END,
                input = CASE
                    WHEN ? IS NOT NULL AND ? != '' THEN ?
                    ELSE input
                END,
                output = CASE
                    WHEN ? IS NOT NULL AND ? != '' THEN ?
                    ELSE output
                END,
                exit_code = COALESCE(?, exit_code)
            WHERE project_id = ?
              AND intent_id = ?
              AND worker = ?
              AND action_key = ?
              AND action_key IS NOT NULL
            """,
            [
                (
                    a.tool[:4096],
                    a.tool[:4096],
                    a.tool[:4096],
                    a.input[:4096],
                    a.input[:4096],
                    a.input[:4096],
                    a.output[:4096],
                    a.output[:4096],
                    a.output[:4096],
                    a.exit_code,
                    project_id,
                    intent_id,
                    body.worker,
                    a.action_key,
                )
                for a in body.actions
                if a.action_key
            ],
        )
    return {"status": "ok", "count": len(body.actions)}


@router.get(
    "/projects/{project_id}/actions",
    response_model=list[ActionRow],
)
def get_actions(
    project_id: str,
    tool: str | None = None,
    worker: str | None = None,
    intent_id: str | None = None,
    q: str | None = None,
    limit: int = Query(default=200, le=1000),
    offset: int = Query(default=0, ge=0),
):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        clauses = ["project_id = ?"]
        params: list[str | int] = [project_id]
        if tool:
            clauses.append("tool = ?")
            params.append(tool)
        if worker:
            clauses.append("worker = ?")
            params.append(worker)
        if intent_id:
            clauses.append("intent_id = ?")
            params.append(intent_id)
        if q:
            clauses.append("(input LIKE ? OR output LIKE ?)")
            like = f"%{q}%"
            params.extend([like, like])
        where = " AND ".join(clauses)
        params.extend([limit, offset])
        rows = conn.execute(
            f"SELECT id, project_id, intent_id, worker, tool, input, output, exit_code, created_at FROM task_actions WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            params,
        ).fetchall()
        return [
            ActionRow(
                id=r[0],
                project_id=r[1],
                intent_id=r[2],
                worker=r[3],
                tool=r[4],
                input=r[5],
                output=r[6],
                exit_code=r[7],
                created_at=r[8],
            )
            for r in rows
        ]


@router.get(
    "/projects/{project_id}/actions/stats",
    response_model=ActionStats,
)
def get_action_stats(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        total = conn.execute(
            "SELECT COUNT(*) FROM task_actions WHERE project_id = ?",
            (project_id,),
        ).fetchone()[0]
        tool_rows = conn.execute(
            "SELECT tool, COUNT(*) FROM task_actions WHERE project_id = ? GROUP BY tool ORDER BY COUNT(*) DESC",
            (project_id,),
        ).fetchall()
        worker_rows = conn.execute(
            "SELECT worker, COUNT(*) FROM task_actions WHERE project_id = ? GROUP BY worker ORDER BY COUNT(*) DESC",
            (project_id,),
        ).fetchall()
        return ActionStats(
            total=total,
            by_tool={r[0]: r[1] for r in tool_rows},
            by_worker={r[0]: r[1] for r in worker_rows},
        )
