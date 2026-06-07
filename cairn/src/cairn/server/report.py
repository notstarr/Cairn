"""Penetration test report generation module."""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any

import requests

from cairn.server.db import get_conn

LOG = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# LLM Configuration (from environment)
# ──────────────────────────────────────────────────────────────────────────────

def _llm_config() -> dict[str, str]:
    return {
        "base_url": os.environ.get("REPORT_API_URL", "https://your-api-provider.example.com/v1"),
        "api_key": os.environ.get("REPORT_API_KEY", "sk-your-api-key-here"),
        "model": os.environ.get("REPORT_MODEL", "deepseek-v4-pro"),
    }


# ──────────────────────────────────────────────────────────────────────────────
# Data Collection
# ──────────────────────────────────────────────────────────────────────────────

def collect_project_data(project_id: str) -> dict[str, Any]:
    """Gather all project data needed for report generation."""
    with get_conn() as conn:
        project = conn.execute(
            "SELECT id, title, target_type, status, created_at FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
        if not project:
            return {}

        facts = conn.execute(
            "SELECT id, description FROM facts WHERE project_id = ? ORDER BY id",
            (project_id,),
        ).fetchall()

        intents = conn.execute(
            "SELECT id, description, creator, worker, created_at, concluded_at, to_fact_id FROM intents WHERE project_id = ? ORDER BY created_at",
            (project_id,),
        ).fetchall()

        intent_sources = conn.execute(
            "SELECT intent_id, fact_id FROM intent_sources WHERE project_id = ?",
            (project_id,),
        ).fetchall()

        vulns = conn.execute(
                        """
                        SELECT id, title, severity, description, evidence, status, reported_by, reviewed_by, review_reason, created_at
                        FROM vulns
                        WHERE project_id = ?
                            AND severity != 'ignore'
                            AND status != 'invalid'
                        ORDER BY CASE severity
                            WHEN 'critical' THEN 0
                            WHEN 'high' THEN 1
                            WHEN 'medium' THEN 2
                            WHEN 'low' THEN 3
                            WHEN 'info' THEN 4
                            ELSE 5
                        END
                        """,
            (project_id,),
        ).fetchall()

        actions = conn.execute(
            "SELECT tool, input, output, worker, intent_id, created_at FROM task_actions WHERE project_id = ? ORDER BY id",
            (project_id,),
        ).fetchall()

        usage = conn.execute(
            "SELECT SUM(input_tokens), SUM(output_tokens), SUM(duration_ms), COUNT(*) FROM task_usage WHERE project_id = ?",
            (project_id,),
        ).fetchone()

        hints = conn.execute(
            "SELECT content, creator, created_at FROM hints WHERE project_id = ? ORDER BY created_at",
            (project_id,),
        ).fetchall()

    # Build intent source map
    source_map: dict[str, list[str]] = {}
    for row in intent_sources:
        source_map.setdefault(row[0], []).append(row[1])

    return {
        "project": {
            "id": project[0],
            "title": project[1],
            "target_type": project[2],
            "status": project[3],
            "created_at": project[4],
        },
        "facts": [{"id": r[0], "description": r[1]} for r in facts],
        "intents": [
            {
                "id": r[0],
                "description": r[1],
                "creator": r[2],
                "worker": r[3],
                "created_at": r[4],
                "concluded_at": r[5],
                "to_fact_id": r[6],
                "from_facts": source_map.get(r[0], []),
            }
            for r in intents
        ],
        "vulns": [
            {
                "id": r[0],
                "title": r[1],
                "severity": r[2],
                "description": r[3],
                "evidence": r[4],
                "status": r[5],
                "reported_by": r[6],
                "reviewed_by": r[7],
                "review_reason": r[8],
                "created_at": r[9],
            }
            for r in vulns
        ],
        "actions": [
            {
                "tool": r[0],
                "input": r[1],
                "output": r[2][:500],
                "worker": r[3],
                "intent_id": r[4],
                "created_at": r[5],
            }
            for r in actions
        ],
        "usage": {
            "input_tokens": usage[0] or 0,
            "output_tokens": usage[1] or 0,
            "duration_ms": usage[2] or 0,
            "task_count": usage[3] or 0,
        },
        "hints": [{"content": r[0], "creator": r[1], "created_at": r[2]} for r in hints],
    }


# ──────────────────────────────────────────────────────────────────────────────
# Template-based Report (no LLM)
# ──────────────────────────────────────────────────────────────────────────────

def render_template_report(data: dict[str, Any]) -> str:
    """Generate a structured report using pure templates (no LLM)."""
    p = data["project"]
    vulns = data["vulns"]
    facts = data["facts"]
    intents = data["intents"]
    actions = data["actions"]
    usage = data["usage"]
    hints = data["hints"]

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    # Severity counts
    sev_counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    for v in vulns:
        s = v["severity"].lower()
        sev_counts[s] = sev_counts.get(s, 0) + 1

    total_vulns = sum(sev_counts.values())
    if sev_counts["critical"] > 0:
        risk_level = "严重 (Critical)"
    elif sev_counts["high"] > 0:
        risk_level = "高 (High)"
    elif sev_counts["medium"] > 0:
        risk_level = "中 (Medium)"
    elif sev_counts["low"] > 0:
        risk_level = "低 (Low)"
    else:
        risk_level = "信息 (Info)"

    lines: list[str] = []
    lines.append(f"# 渗透测试报告\n")
    lines.append(f"---\n")

    # ── Section 1: Project Info ──
    lines.append(f"## 1. 项目信息\n")
    lines.append(f"| 项目 | 详情 |")
    lines.append(f"|------|------|")
    lines.append(f"| 项目编号 | {p['id']} |")
    lines.append(f"| 项目名称 | {p['title']} |")
    lines.append(f"| 目标类型 | {p['target_type']} |")
    lines.append(f"| 项目状态 | {p['status']} |")
    lines.append(f"| 开始时间 | {p['created_at']} |")
    lines.append(f"| 报告生成 | {now} |")
    lines.append(f"| 发现总数 | {len(facts)} |")
    lines.append(f"| 漏洞总数 | {total_vulns} |")
    lines.append("")

    # ── Section 2: Risk Rating ──
    lines.append(f"## 2. 风险评级\n")
    lines.append(f"| 严重级别 | 数量 |")
    lines.append(f"|---------|------|")
    lines.append(f"| 🔴 Critical | {sev_counts['critical']} |")
    lines.append(f"| 🟠 High | {sev_counts['high']} |")
    lines.append(f"| 🟡 Medium | {sev_counts['medium']} |")
    lines.append(f"| 🔵 Low | {sev_counts['low']} |")
    lines.append(f"| ⚪ Info | {sev_counts['info']} |")
    lines.append(f"")
    lines.append(f"**整体风险等级: {risk_level}**\n")

    # ── Section 3: Vulns ──
    lines.append(f"## 3. 漏洞详情\n")
    if not vulns:
        lines.append("_本次测试未发现漏洞。_\n")
    for i, v in enumerate(vulns, 1):
        lines.append(f"### 3.{i} [{v['severity'].upper()}] {v['title']}\n")
        lines.append(f"| 属性 | 值 |")
        lines.append(f"|------|---|")
        lines.append(f"| 严重程度 | {v['severity']} |")
        lines.append(f"| 状态 | {v['status']} |")
        lines.append(f"| 发现者 | {v['reported_by']} |")
        lines.append(f"| 审核者 | {v['reviewed_by'] or '待审核'} |")
        lines.append(f"| 审核原因 | {v['review_reason'] or '待审核'} |")
        lines.append(f"| 发现时间 | {v['created_at']} |")
        lines.append(f"")
        lines.append(f"**描述:**\n{v['description']}\n")
        if v["evidence"]:
            lines.append(f"**证据:**\n```\n{v['evidence']}\n```\n")

    # ── Section 4: Testing Process ──
    lines.append(f"## 4. 测试过程\n")

    # Build fact map for lookup
    fact_map = {f["id"]: f["description"] for f in facts}

    # Group actions by intent
    action_by_intent: dict[str, list[dict]] = {}
    for a in actions:
        key = a.get("intent_id") or "_none"
        action_by_intent.setdefault(key, []).append(a)

    for i, intent in enumerate(intents, 1):
        from_descs = [fact_map.get(fid, fid) for fid in intent["from_facts"]]
        to_desc = fact_map.get(intent["to_fact_id"], "") if intent["to_fact_id"] else ""

        lines.append(f"### 步骤 {i}: {intent['description'][:100]}\n")
        lines.append(f"- **执行者**: {intent['worker'] or intent['creator']}")
        lines.append(f"- **开始时间**: {intent['created_at']}")
        if intent['concluded_at']:
            lines.append(f"- **完成时间**: {intent['concluded_at']}")
        if from_descs:
            lines.append(f"- **基于发现**: {'; '.join(d[:80] for d in from_descs)}")
        if to_desc:
            lines.append(f"- **结论**: {to_desc[:200]}")

        # Show key actions for this intent
        intent_actions = action_by_intent.get(intent["id"], [])
        if intent_actions:
            # Show max 5 most relevant actions
            shown = intent_actions[:5]
            lines.append(f"- **关键操作**:")
            for a in shown:
                tool = a["tool"]
                inp = a["input"][:120]
                lines.append(f"  - `[{tool}]` {inp}")
            if len(intent_actions) > 5:
                lines.append(f"  - _...及其他 {len(intent_actions) - 5} 个操作_")

        lines.append("")

    # ── Section 5: Findings Summary ──
    lines.append(f"## 5. 发现汇总\n")
    for f in facts:
        lines.append(f"- **{f['id']}**: {f['description'][:150]}")
    lines.append("")

    # ── Section 6: Statistics ──
    lines.append(f"## 6. 测试统计\n")
    lines.append(f"| 指标 | 数值 |")
    lines.append(f"|------|------|")
    lines.append(f"| 总任务数 | {usage['task_count']} |")
    lines.append(f"| 输入 Token | {usage['input_tokens']:,} |")
    lines.append(f"| 输出 Token | {usage['output_tokens']:,} |")
    lines.append(f"| 总耗时 | {usage['duration_ms'] // 1000}s |")
    lines.append(f"| 工具调用数 | {len(actions)} |")
    lines.append(f"| 测试步骤数 | {len(intents)} |")
    lines.append("")

    if hints:
        lines.append(f"## 7. 测试指引\n")
        for h in hints:
            lines.append(f"- [{h['created_at']}] ({h['creator']}): {h['content'][:200]}")
        lines.append("")

    lines.append("---\n")
    lines.append("_本报告由 Cairn 自动化渗透测试平台生成。_")

    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────────────────────
# LLM-Enhanced Report
# ──────────────────────────────────────────────────────────────────────────────

REPORT_SYSTEM_PROMPT = """你是一名资深渗透测试工程师，正在编写一份专业的渗透测试报告。

要求：
1. 严格按照给定的报告格式输出
2. 使用中文撰写，技术术语保留英文
3. 分析测试过程的逻辑关系，不要简单罗列
4. 对漏洞给出具体的修复建议
5. 执行摘要要简明扼要，突出关键风险
6. 测试过程要体现"为什么做→做了什么→发现了什么"的逻辑链"""

REPORT_USER_PROMPT_TEMPLATE = """基于以下渗透测试数据，生成一份完整的渗透测试报告。

严格使用以下固定格式（不要修改标题和结构）：

```
# 渗透测试报告

## 1. 项目信息
（直接使用下面的项目数据填写表格）

## 2. 执行摘要
（2-3段，概述：测试目标和范围、关键发现、整体风险评估）

## 3. 风险评级
（表格形式列出各级别漏洞数量，给出整体风险等级）

## 4. 漏洞详情
（每个漏洞：标题、严重程度、描述、证据、影响分析、修复建议）

## 5. 测试过程
（按时间线，每个阶段：目标、执行的关键操作、发现结果）
（体现攻击路径的逻辑推进：初始侦察→服务发现→漏洞探测→利用验证）

## 6. 发现汇总
（所有 facts 的分类汇总）

## 7. 结论与建议
（总结风险、优先修复建议、安全加固建议）
```

---
项目数据：

项目编号: {project_id}
项目名称: {title}
目标类型: {target_type}
项目状态: {status}
开始时间: {created_at}

---
知识图谱-发现 (Facts):
{facts_text}

---
知识图谱-探索步骤 (Intents):
{intents_text}

---
漏洞记录 (Vulnerabilities):
{vulns_text}

---
测试指引 (Hints):
{hints_text}

请严格按照上述格式输出完整报告。"""


def _format_data_for_llm(data: dict[str, Any]) -> str:
    """Format collected data into the LLM prompt."""
    p = data["project"]
    facts = data["facts"]
    intents = data["intents"]
    vulns = data["vulns"]
    actions = data["actions"]
    hints = data["hints"]

    # Facts
    facts_text = "\n".join(f"- [{f['id']}] {f['description']}" for f in facts) or "无"

    # Intents
    fact_map = {f["id"]: f["description"] for f in facts}
    intents_parts = []
    for intent in intents:
        from_descs = [fact_map.get(fid, fid) for fid in intent["from_facts"]]
        to_desc = fact_map.get(intent["to_fact_id"], "") if intent.get("to_fact_id") else ""
        line = f"- [{intent['id']}] {intent['description']}"
        if intent["worker"]:
            line += f" (worker: {intent['worker']})"
        if from_descs:
            line += f"\n  基于: {'; '.join(d[:60] for d in from_descs)}"
        if to_desc:
            line += f"\n  结论: {to_desc[:150]}"
        intents_parts.append(line)
    intents_text = "\n".join(intents_parts) or "无"

    # Vulns
    vuln_parts = []
    for v in vulns:
        part = f"- [{v['severity'].upper()}] {v['title']}\n  描述: {v['description']}"
        if v["evidence"]:
            part += f"\n  证据: {v['evidence'][:300]}"
        vuln_parts.append(part)
    vulns_text = "\n".join(vuln_parts) or "无"

    # Hints
    hints_text = "\n".join(f"- {h['content']}" for h in hints) or "无"

    return REPORT_USER_PROMPT_TEMPLATE.format(
        project_id=p["id"],
        title=p["title"],
        target_type=p["target_type"],
        status=p["status"],
        created_at=p["created_at"],
        facts_text=facts_text,
        intents_text=intents_text,
        vulns_text=vulns_text,
        hints_text=hints_text,
    )


def generate_llm_report(data: dict[str, Any]) -> str:
    """Generate report using LLM. Returns markdown string."""
    config = _llm_config()
    prompt = _format_data_for_llm(data)

    LOG.info("generating LLM report model=%s prompt_len=%d", config["model"], len(prompt))

    try:
        response = requests.post(
            f"{config['base_url']}/chat/completions",
            headers={
                "Authorization": f"Bearer {config['api_key']}",
                "Content-Type": "application/json",
            },
            json={
                "model": config["model"],
                "messages": [
                    {"role": "system", "content": REPORT_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": 8192,
                "temperature": 0.3,
            },
            timeout=300,
        )
        response.raise_for_status()
        result = response.json()
        content = result["choices"][0]["message"]["content"]
        return content
    except Exception as exc:
        LOG.error("LLM report generation failed: %s", exc)
        raise
