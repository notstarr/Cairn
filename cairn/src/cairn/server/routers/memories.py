from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

from fastapi import APIRouter, HTTPException

from cairn.server.db import get_conn
from cairn.server.models import (
    CreateMemoryRequest,
    Memory,
    NodeFeedbackMemoryRequest,
    UpdateMemoryRequest,
)
from cairn.server.services import get_project_or_404, utcnow

router = APIRouter(tags=["memories"])

_NODE_FEEDBACK_PROMPT = """你是一名渗透测试复盘专家。请根据用户对某个图节点的反馈，提炼一条“可复用”的项目记忆。

要求：
1) 必须结合用户反馈 reason 和节点上下文，不要泛化空话。
2) 重点输出“下次如何更快判断/执行”的可操作经验。
3) 不要包含具体敏感信息（token、cookie、密钥、完整域名参数）。
4) memory 最多 3 句话，中文。

请只返回 JSON 对象：
{
  "memory": "string",
  "confidence": 0.0,
  "tags": ["string"],
  "rationale": "string"
}
"""


def _row_to_memory(row) -> Memory:
    return Memory(
        id=row["id"],
        scope=row["scope"],
        project_id=row["project_id"],
        content=row["content"],
        enabled=bool(row["enabled"]),
        source=row["source"],
        created_at=row["created_at"],
    )


def _compact_text(value: str | None, *, limit: int = 280) -> str:
    text = (value or "").strip().replace("\n", " ").replace("\r", " ")
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return f"{text[:limit]}..."


def _get_node_context(conn: Any, project_id: str, node_type: str, node_id: str) -> dict[str, Any]:
    project_row = get_project_or_404(conn, project_id)
    origin_row = conn.execute(
        "SELECT description FROM facts WHERE project_id = ? AND id = 'origin'",
        (project_id,),
    ).fetchone()
    goal_row = conn.execute(
        "SELECT description FROM facts WHERE project_id = ? AND id = 'goal'",
        (project_id,),
    ).fetchone()

    context: dict[str, Any] = {
        "project": {
            "id": project_id,
            "title": project_row["title"],
            "target_type": project_row["target_type"],
            "origin": _compact_text(origin_row["description"] if origin_row else "", limit=800),
            "goal": _compact_text(goal_row["description"] if goal_row else "", limit=800),
        },
        "node": {},
        "upstream_intents": [],
        "downstream_intents": [],
        "source_facts": [],
        "target_fact": None,
        "recent_actions": [],
        "recent_runs": [],
    }
    related_intent_ids: set[str] = set()

    if node_type == "fact":
        fact_row = conn.execute(
            "SELECT id, description FROM facts WHERE project_id = ? AND id = ?",
            (project_id, node_id),
        ).fetchone()
        if not fact_row:
            raise HTTPException(404, "fact node not found")
        context["node"] = {
            "type": "fact",
            "id": fact_row["id"],
            "description": _compact_text(fact_row["description"], limit=1400),
        }
        upstream_rows = conn.execute(
            """
            SELECT id, description, creator, worker, created_at, concluded_at
            FROM intents
            WHERE project_id = ? AND to_fact_id = ?
            ORDER BY created_at DESC LIMIT 5
            """,
            (project_id, node_id),
        ).fetchall()
        downstream_rows = conn.execute(
            """
            SELECT i.id, i.description, i.creator, i.worker, i.created_at, i.concluded_at
            FROM intents i
            JOIN intent_sources s
              ON i.id = s.intent_id AND i.project_id = s.project_id
            WHERE i.project_id = ? AND s.fact_id = ?
            ORDER BY i.created_at DESC LIMIT 5
            """,
            (project_id, node_id),
        ).fetchall()
        context["upstream_intents"] = [
            {
                "id": row["id"],
                "description": _compact_text(row["description"], limit=360),
                "creator": row["creator"],
                "worker": row["worker"],
                "created_at": row["created_at"],
                "concluded_at": row["concluded_at"],
            }
            for row in upstream_rows
        ]
        context["downstream_intents"] = [
            {
                "id": row["id"],
                "description": _compact_text(row["description"], limit=360),
                "creator": row["creator"],
                "worker": row["worker"],
                "created_at": row["created_at"],
                "concluded_at": row["concluded_at"],
            }
            for row in downstream_rows
        ]
        related_intent_ids.update(row["id"] for row in upstream_rows)
        related_intent_ids.update(row["id"] for row in downstream_rows)
    else:
        intent_row = conn.execute(
            """
            SELECT id, to_fact_id, description, creator, worker, created_at, concluded_at, last_heartbeat_at
            FROM intents
            WHERE project_id = ? AND id = ?
            """,
            (project_id, node_id),
        ).fetchone()
        if not intent_row:
            raise HTTPException(404, "intent node not found")
        context["node"] = {
            "type": "intent",
            "id": intent_row["id"],
            "description": _compact_text(intent_row["description"], limit=1400),
            "creator": intent_row["creator"],
            "worker": intent_row["worker"],
            "created_at": intent_row["created_at"],
            "concluded_at": intent_row["concluded_at"],
            "last_heartbeat_at": intent_row["last_heartbeat_at"],
        }
        source_rows = conn.execute(
            """
            SELECT f.id, f.description
            FROM facts f
            JOIN intent_sources s
              ON f.id = s.fact_id AND f.project_id = s.project_id
            WHERE s.project_id = ? AND s.intent_id = ?
            ORDER BY f.id LIMIT 8
            """,
            (project_id, node_id),
        ).fetchall()
        context["source_facts"] = [
            {"id": row["id"], "description": _compact_text(row["description"], limit=320)}
            for row in source_rows
        ]
        if intent_row["to_fact_id"]:
            target_row = conn.execute(
                "SELECT id, description FROM facts WHERE project_id = ? AND id = ?",
                (project_id, intent_row["to_fact_id"]),
            ).fetchone()
            if target_row:
                context["target_fact"] = {
                    "id": target_row["id"],
                    "description": _compact_text(target_row["description"], limit=320),
                }
        related_intent_ids.add(node_id)

    if related_intent_ids:
        placeholders = ",".join("?" for _ in related_intent_ids)
        params = [project_id, *sorted(related_intent_ids)]
        action_rows = conn.execute(
            f"""
            SELECT worker, tool, input, output, exit_code, created_at
            FROM task_actions
            WHERE project_id = ? AND intent_id IN ({placeholders})
            ORDER BY id DESC LIMIT 20
            """,
            params,
        ).fetchall()
        run_rows = conn.execute(
            f"""
            SELECT task_type, worker, worker_type, outcome, duration_ms, created_at
            FROM task_runs
            WHERE project_id = ? AND intent_id IN ({placeholders})
            ORDER BY id DESC LIMIT 20
            """,
            params,
        ).fetchall()
        context["recent_actions"] = [
            {
                "worker": row["worker"],
                "tool": row["tool"],
                "exit_code": row["exit_code"],
                "input": _compact_text(row["input"], limit=180),
                "output": _compact_text(row["output"], limit=180),
                "created_at": row["created_at"],
            }
            for row in action_rows
        ]
        context["recent_runs"] = [
            {
                "task_type": row["task_type"],
                "worker": row["worker"],
                "worker_type": row["worker_type"],
                "outcome": row["outcome"],
                "duration_ms": row["duration_ms"],
                "created_at": row["created_at"],
            }
            for row in run_rows
        ]
    return context


def _generate_memory_from_feedback(context: dict[str, Any], reason: str, feedback_type: str) -> str:
    base_url = (
        os.environ.get("REPORT_API_URL")
        or os.environ.get("PI_BASE_URL")
        or os.environ.get("OPENCODE_BASE_URL")
        or "https://your-api-provider.example.com/v1"
    ).rstrip("/")
    api_key = (
        os.environ.get("REPORT_API_KEY")
        or os.environ.get("PI_API_KEY")
        or os.environ.get("OPENCODE_API_KEY")
        or "sk-your-api-key-here"
    )
    model = (
        os.environ.get("REPORT_MODEL")
        or os.environ.get("PI_MODEL")
        or os.environ.get("OPENCODE_MODEL")
        or "deepseek-v4-pro"
    )

    prompt = (
        f"{_NODE_FEEDBACK_PROMPT}\n\n"
        f"用户反馈类型: {feedback_type}\n"
        f"用户反馈原因: {_compact_text(reason, limit=2000)}\n\n"
        f"节点上下文(JSON):\n{json.dumps(context, ensure_ascii=False)}"
    )
    payload = json.dumps(
        {
            "model": model,
            "max_tokens": 900,
            "temperature": 0.2,
            "messages": [{"role": "user", "content": prompt}],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = json.loads(resp.read())
        text = raw["choices"][0]["message"]["content"].strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if len(lines) >= 3:
                text = "\n".join(lines[1:-1]).strip()
        parsed = json.loads(text)
        memory = _compact_text(str(parsed.get("memory", "")).strip(), limit=1200)
        if memory:
            return memory
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"memory generation failed: {exc}") from exc
    raise HTTPException(502, "memory generation returned empty content")


@router.get("/memories", response_model=list[Memory])
def list_memories(scope: str | None = None):
    with get_conn() as conn:
        if scope:
            rows = conn.execute(
                "SELECT * FROM memories WHERE scope = ? ORDER BY created_at DESC", (scope,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM memories ORDER BY created_at DESC").fetchall()
        return [_row_to_memory(r) for r in rows]


@router.post("/memories", response_model=Memory, status_code=201)
def create_memory(body: CreateMemoryRequest):
    if body.scope == "project" and not body.project_id:
        raise HTTPException(400, "project_id is required for project-scoped memories")
    if body.scope == "global" and body.project_id:
        raise HTTPException(400, "project_id must be null for global memories")
    with get_conn() as conn:
        if body.project_id:
            row = conn.execute("SELECT id FROM projects WHERE id = ?", (body.project_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"project {body.project_id} not found")
        now = utcnow()
        cursor = conn.execute(
            "INSERT INTO memories (scope, project_id, content, source, created_at) VALUES (?, ?, ?, ?, ?)",
            (body.scope, body.project_id, body.content, body.source, now),
        )
        return Memory(
            id=cursor.lastrowid,
            scope=body.scope,
            project_id=body.project_id,
            content=body.content,
            enabled=True,
            source=body.source,
            created_at=now,
        )


@router.patch("/memories/{memory_id}", response_model=Memory)
def update_memory(memory_id: int, body: UpdateMemoryRequest):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        if not row:
            raise HTTPException(404, "memory not found")
        updates = []
        params = []
        if body.content is not None:
            content = body.content.strip()
            if not content:
                raise HTTPException(400, "content must not be empty")
            updates.append("content = ?")
            params.append(content)
        if body.enabled is not None:
            updates.append("enabled = ?")
            params.append(int(body.enabled))
        if not updates:
            return _row_to_memory(row)
        params.append(memory_id)
        conn.execute(f"UPDATE memories SET {', '.join(updates)} WHERE id = ?", params)
        updated = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return _row_to_memory(updated)


@router.delete("/memories/{memory_id}", status_code=204)
def delete_memory(memory_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM memories WHERE id = ?", (memory_id,)).fetchone()
        if not row:
            raise HTTPException(404, "memory not found")
        conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))


@router.get("/projects/{project_id}/memories", response_model=list[Memory])
def get_project_memories(project_id: str, linked_only: bool = False):
    """Get memories for a project.

    - linked_only=false (default): global enabled + linked project memories (used by dispatcher).
    - linked_only=true: only memories explicitly linked via project_memory_loads (used by dashboard).
    """
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            raise HTTPException(404, "project not found")
        if linked_only:
            rows = conn.execute("""
                SELECT m.* FROM memories m
                WHERE m.id IN (SELECT memory_id FROM project_memory_loads WHERE project_id = ?)
                ORDER BY m.scope, m.created_at
            """, (project_id,)).fetchall()
        else:
            rows = conn.execute("""
                SELECT m.* FROM memories m
                WHERE (m.scope = 'global' AND m.enabled = 1)
                   OR m.id IN (SELECT memory_id FROM project_memory_loads WHERE project_id = ?)
                ORDER BY m.scope, m.created_at
            """, (project_id,)).fetchall()
        return [_row_to_memory(r) for r in rows]


@router.post("/projects/{project_id}/memories/from-node-feedback", response_model=Memory, status_code=201)
def create_memory_from_node_feedback(project_id: str, body: NodeFeedbackMemoryRequest):
    with get_conn() as conn:
        context = _get_node_context(conn, project_id, body.node_type, body.node_id)
    memory_text = _generate_memory_from_feedback(context, body.reason, body.feedback_type)

    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        now = utcnow()
        source = f"node_feedback:{body.node_type}:{body.node_id}:{body.feedback_type}"
        cursor = conn.execute(
            "INSERT INTO memories (scope, project_id, content, source, created_at) VALUES (?, ?, ?, ?, ?)",
            ("project", project_id, memory_text, source, now),
        )
        return Memory(
            id=cursor.lastrowid,
            scope="project",
            project_id=project_id,
            content=memory_text,
            enabled=True,
            source=source,
            created_at=now,
        )
