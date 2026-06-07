from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse

from cairn.server.db import get_conn
from cairn.server.models import CreateVulnRequest, UpdateVulnRequest, Vuln
from cairn.server.services import get_project_or_404, next_vuln_id, utcnow

router = APIRouter(tags=["vulns"])

VULN_SEVERITIES = ("critical", "high", "medium", "low", "info", "ignore")


def _invalidate_project_report_cache(conn, project_id: str) -> None:
    conn.execute("DELETE FROM report_cache WHERE project_id = ? AND mode = 'llm'", (project_id,))


@router.get("/projects/{project_id}/vulns", response_model=list[Vuln])
def list_vulns(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        rows = conn.execute(
            "SELECT * FROM vulns WHERE project_id = ? ORDER BY created_at DESC",
            (project_id,),
        ).fetchall()
        return [
            Vuln(
                id=r["id"],
                project_id=r["project_id"],
                title=r["title"],
                severity=r["severity"],
                description=r["description"],
                evidence=r["evidence"],
                status=r["status"],
                invalid_reason=r["invalid_reason"] if "invalid_reason" in r.keys() else "",
                reported_by=r["reported_by"],
                reviewed_by=r["reviewed_by"] if "reviewed_by" in r.keys() else "",
                review_reason=r["review_reason"] if "review_reason" in r.keys() else "",
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]


@router.post("/projects/{project_id}/vulns", response_model=Vuln, status_code=201)
def create_vuln(project_id: str, body: CreateVulnRequest):
    if body.severity not in VULN_SEVERITIES:
        raise HTTPException(422, "severity must be critical/high/medium/low/info/ignore")
    if not body.evidence or not body.evidence.strip():
        raise HTTPException(422, "evidence is required: must include full HTTP request/response or PoC")
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        now = utcnow()
        vid = next_vuln_id(conn, project_id)
        conn.execute(
            "INSERT INTO vulns (id, project_id, title, severity, description, evidence, status, reported_by, reviewed_by, review_reason, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)",
            (vid, project_id, body.title, body.severity, body.description, body.evidence, body.reported_by, body.reviewed_by, body.review_reason, now, now),
        )
        _invalidate_project_report_cache(conn, project_id)
        return Vuln(
            id=vid,
            project_id=project_id,
            title=body.title,
            severity=body.severity,
            description=body.description,
            evidence=body.evidence,
            status="open",
            reported_by=body.reported_by,
            reviewed_by=body.reviewed_by,
            review_reason=body.review_reason,
            created_at=now,
            updated_at=now,
        )


@router.patch("/projects/{project_id}/vulns/{vuln_id}", response_model=Vuln)
def update_vuln(project_id: str, vuln_id: str, body: UpdateVulnRequest):
    if body.severity is not None and body.severity not in VULN_SEVERITIES:
        raise HTTPException(422, "severity must be critical/high/medium/low/info/ignore")
    if body.status is not None and body.status not in ("open", "confirmed", "fixed", "wontfix", "invalid"):
        raise HTTPException(422, "status must be open/confirmed/fixed/wontfix/invalid")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM vulns WHERE id = ? AND project_id = ?", (vuln_id, project_id)
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Vuln not found")
        now = utcnow()
        title = body.title if body.title is not None else row["title"]
        severity = body.severity if body.severity is not None else row["severity"]
        description = body.description if body.description is not None else row["description"]
        evidence = body.evidence if body.evidence is not None else row["evidence"]
        status = body.status if body.status is not None else row["status"]
        invalid_reason = body.invalid_reason if body.invalid_reason is not None else (row["invalid_reason"] if "invalid_reason" in row.keys() else "")
        reviewed_by = body.reviewed_by if body.reviewed_by is not None else (row["reviewed_by"] if "reviewed_by" in row.keys() else "")
        review_reason = body.review_reason if body.review_reason is not None else (row["review_reason"] if "review_reason" in row.keys() else "")
        conn.execute(
            "UPDATE vulns SET title=?, severity=?, description=?, evidence=?, status=?, invalid_reason=?, reviewed_by=?, review_reason=?, updated_at=? WHERE id=? AND project_id=?",
            (title, severity, description, evidence, status, invalid_reason, reviewed_by, review_reason, now, vuln_id, project_id),
        )
        _invalidate_project_report_cache(conn, project_id)
        return Vuln(
            id=vuln_id,
            project_id=project_id,
            title=title,
            severity=severity,
            description=description,
            evidence=evidence,
            status=status,
            invalid_reason=invalid_reason,
            reported_by=row["reported_by"],
            reviewed_by=reviewed_by,
            review_reason=review_reason,
            created_at=row["created_at"],
            updated_at=now,
        )


@router.delete("/projects/{project_id}/vulns/{vuln_id}", status_code=204)
def delete_vuln(project_id: str, vuln_id: str):
    with get_conn() as conn:
        result = conn.execute(
            "DELETE FROM vulns WHERE id = ? AND project_id = ?", (vuln_id, project_id)
        )
        if result.rowcount == 0:
            raise HTTPException(404, "Vuln not found")
        _invalidate_project_report_cache(conn, project_id)


# ──────────────────────────────────────────────────────────────────────────────
# Vuln Invalidation → Global Memory
# ──────────────────────────────────────────────────────────────────────────────

from pydantic import BaseModel as _BaseModel


class InvalidateVulnRequest(_BaseModel):
    reason: str = ""


@router.post("/projects/{project_id}/vulns/{vuln_id}/invalidate")
def invalidate_vuln(project_id: str, vuln_id: str, body: InvalidateVulnRequest):
    """Mark vuln as ignored with optional reason. If reason provided, generate memory via LLM."""
    reason = body.reason.strip()

    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        vuln_row = conn.execute(
            "SELECT * FROM vulns WHERE id = ? AND project_id = ?", (vuln_id, project_id)
        ).fetchone()
        if vuln_row is None:
            raise HTTPException(404, "Vuln not found")

        now = utcnow()
        conn.execute(
            "UPDATE vulns SET severity='ignore', invalid_reason=?, updated_at=? WHERE id=? AND project_id=?",
            (reason, now, vuln_id, project_id),
        )
        _invalidate_project_report_cache(conn, project_id)

        # Gather context
        project_row = conn.execute("SELECT title FROM projects WHERE id = ?", (project_id,)).fetchone()
        origin_fact = conn.execute(
            "SELECT description FROM facts WHERE project_id = ? AND id = 'origin'", (project_id,)
        ).fetchone()

    # Only generate memory if reason is provided
    if reason:
        vuln_data = {
            "title": vuln_row["title"],
            "severity": vuln_row["severity"],
            "description": vuln_row["description"],
            "evidence": vuln_row["evidence"] or "",
        }
        target = origin_fact["description"] if origin_fact else (project_row["title"] if project_row else "")

        import threading
        thread = threading.Thread(
            target=_generate_invalid_vuln_memory,
            args=(project_id, vuln_data, reason, target),
            daemon=True,
        )
        thread.start()
        return {"status": "ok", "message": "Vuln marked ignored, memory generation started"}

    return {"status": "ok", "message": "Vuln marked ignored"}


def _generate_invalid_vuln_memory(project_id: str, vuln: dict, reason: str, target: str):
    """Background: ask LLM to produce a concise memory entry, then save as global memory."""
    import os
    import requests as _requests

    prompt = f"""你是一个渗透测试专家。以下是一个被人工标记为"忽略"的漏洞。请根据漏洞信息和忽略原因，生成一条简洁的经验总结（1-3句话），用于指导未来的渗透测试 AI 避免重复报告此类应忽略的问题。

总结应包含：为什么这个发现应被忽略、未来遇到类似情况应该怎么处理（可能是需要更深入测试、需要绕过某些防护、或者直接忽略此类误报）。

## 目标
{target}

## 漏洞信息
- 标题: {vuln['title']}
- 严重性: {vuln['severity']}
- 描述: {vuln['description']}
- Evidence: {vuln['evidence'][:2000] if vuln['evidence'] else '(无)'}

## 忽略原因
{reason}

请直接输出经验总结，不要输出其他内容。"""

    try:
        base_url = os.environ.get("REPORT_API_URL", "https://your-api-provider.example.com/v1").rstrip("/")
        api_key = os.environ.get("REPORT_API_KEY", "sk-your-api-key-here")
        model = os.environ.get("REPORT_MODEL", "deepseek-v4-pro")

        resp = _requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "max_tokens": 1024,
                "temperature": 0.3,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=120,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip()

        if not content:
            _LOG.warning("empty memory from LLM for vuln invalidation project=%s", project_id)
            return

        # Save as project memory
        with get_conn() as conn:
            now = utcnow()
            conn.execute(
                "INSERT INTO memories (scope, project_id, content, source, created_at) VALUES (?, ?, ?, ?, ?)",
                ("project", project_id, content, f"invalid_vuln", now),
            )
        _LOG.info("invalid vuln memory saved project=%s content=%s", project_id, content[:100])
    except Exception:
        _LOG.exception("failed to generate memory for invalid vuln project=%s", project_id)


# ──────────────────────────────────────────────────────────────────────────────
# Vuln Report: background generation + caching (same pattern as AI report)
# ──────────────────────────────────────────────────────────────────────────────

import logging
import os
import threading
from datetime import datetime, timezone

import requests
from fastapi.responses import JSONResponse

_LOG = logging.getLogger(__name__)


@router.get("/projects/{project_id}/vulns/{vuln_id}/report/status")
def get_vuln_report_status(project_id: str, vuln_id: str):
    """Get the cached vuln report status."""
    cache_key = f"vuln:{vuln_id}"
    with get_conn() as conn:
        row = conn.execute(
            "SELECT status, content, error, created_at FROM report_cache WHERE project_id = ? AND mode = ?",
            (project_id, cache_key),
        ).fetchone()
    if not row:
        return JSONResponse({"status": "none"})
    result = {"status": row["status"], "created_at": row["created_at"]}
    if row["status"] == "done":
        result["content"] = row["content"]
    elif row["status"] == "error":
        result["error"] = row["error"]
    return JSONResponse(result)


@router.post("/projects/{project_id}/vulns/{vuln_id}/report/generate")
def trigger_vuln_report_generation(project_id: str, vuln_id: str):
    """Start background LLM vuln report generation."""
    cache_key = f"vuln:{vuln_id}"

    with get_conn() as conn:
        get_project_or_404(conn, project_id)
        vuln_row = conn.execute(
            "SELECT * FROM vulns WHERE id = ? AND project_id = ?", (vuln_id, project_id)
        ).fetchone()
        if vuln_row is None:
            raise HTTPException(404, "Vuln not found")

        # Check if already generating
        cache_row = conn.execute(
            "SELECT status FROM report_cache WHERE project_id = ? AND mode = ?",
            (project_id, cache_key),
        ).fetchone()
        if cache_row and cache_row["status"] == "generating":
            return JSONResponse({"status": "generating", "message": "Already generating"})

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            """INSERT INTO report_cache (project_id, mode, status, content, error, created_at)
               VALUES (?, ?, 'generating', '', '', ?)
               ON CONFLICT(project_id, mode)
               DO UPDATE SET status='generating', content='', error='', created_at=?""",
            (project_id, cache_key, now, now),
        )

        # Gather context for the report
        project_row = conn.execute(
            "SELECT id, title, target_type, created_at FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
        origin_fact = conn.execute(
            "SELECT description FROM facts WHERE project_id = ? AND id = 'origin'",
            (project_id,),
        ).fetchone()
        goal_fact = conn.execute(
            "SELECT description FROM facts WHERE project_id = ? AND id = 'goal'",
            (project_id,),
        ).fetchone()

    vuln_data = {
        "title": vuln_row["title"],
        "severity": vuln_row["severity"],
        "description": vuln_row["description"],
        "evidence": vuln_row["evidence"],
        "status": vuln_row["status"],
        "reported_by": vuln_row["reported_by"],
        "reviewed_by": vuln_row["reviewed_by"] if "reviewed_by" in vuln_row.keys() else "",
        "review_reason": vuln_row["review_reason"] if "review_reason" in vuln_row.keys() else "",
        "created_at": vuln_row["created_at"],
    }
    target = origin_fact["description"] if origin_fact else (project_row["title"] if project_row else "Unknown")
    goal = goal_fact["description"] if goal_fact else ""

    thread = threading.Thread(
        target=_generate_vuln_report_bg,
        args=(project_id, vuln_id, vuln_data, target, goal),
        daemon=True,
    )
    thread.start()

    return JSONResponse({"status": "generating"})


def _generate_vuln_report_bg(project_id: str, vuln_id: str, vuln: dict, target: str, goal: str):
    """Background worker for vuln report generation."""
    cache_key = f"vuln:{vuln_id}"
    try:
        prompt = _VULN_REPORT_PROMPT.format(
            target=target,
            goal=goal,
            title=vuln["title"],
            severity=vuln["severity"],
            description=vuln["description"],
            evidence=vuln["evidence"] or "(无)",
            status=vuln["status"],
            reported_by=vuln["reported_by"],
            reviewed_by=vuln.get("reviewed_by", ""),
            review_reason=vuln.get("review_reason", ""),
            created_at=vuln["created_at"],
        )

        base_url = os.environ.get("REPORT_API_URL", "https://your-api-provider.example.com/v1").rstrip("/")
        api_key = os.environ.get("REPORT_API_KEY", "sk-your-api-key-here")
        model = os.environ.get("REPORT_MODEL", "deepseek-v4-pro")

        resp = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "max_tokens": 8192,
                "temperature": 0.3,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=300,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with get_conn() as conn:
            conn.execute(
                """UPDATE report_cache SET status='done', content=?, error='', created_at=?
                   WHERE project_id=? AND mode=?""",
                (content, now, project_id, cache_key),
            )
    except Exception as exc:
        _LOG.error("vuln report generation failed vuln=%s: %s", vuln_id, exc)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with get_conn() as conn:
            conn.execute(
                """UPDATE report_cache SET status='error', error=?, created_at=?
                   WHERE project_id=? AND mode=?""",
                (str(exc)[:500], now, project_id, cache_key),
            )


_VULN_REPORT_PROMPT = """你是一名资深渗透测试工程师，请根据以下漏洞数据生成一份专业的单漏洞详细报告（Markdown 格式）。

## 输入数据

**测试目标**: {target}
**测试目的**: {goal}

**漏洞标题**: {title}
**严重程度**: {severity}
**漏洞描述**: {description}
**Evidence / PoC 数据**:
```
{evidence}
```
**状态**: {status}
**发现者**: {reported_by}
**审核者**: {reviewed_by}
**审核原因**: {review_reason}
**发现时间**: {created_at}

## 输出要求

请生成以下结构的 Markdown 报告，内容必须完全基于上面提供的数据，不要编造不存在的信息：

1. **标题**：漏洞标题（一级标题）
2. **基本信息表格**：包含漏洞类型、严重程度、影响目标、攻击入口等
3. **漏洞描述**：用 2-3 段话清晰描述漏洞的本质和利用条件
4. **攻击路径**：用 ASCII 图或编号步骤展示攻击流程
5. **复现步骤**：编号列表，每步包含具体命令/请求（从 Evidence 中提取或推导）
6. **已验证操作**（如果 evidence 包含多个操作）：表格形式列出
7. **影响评估**：从 CIA 三元组角度分析影响
8. **修复建议**：针对性的修复方案

格式要求：
- 使用中文
- 代码块标注语言类型（bash/python/http/json）
- 完整 HTTP 请求用 ```http 包裹
- 如果 evidence 中包含完整请求/响应，必须完整保留在复现步骤中
- 不要编造未在输入数据中出现的 URL、参数或响应内容
- 直接输出 Markdown，不要包裹在代码块中
"""
