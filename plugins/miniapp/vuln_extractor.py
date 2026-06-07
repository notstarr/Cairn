"""Auto vulnerability extraction for miniapp projects.

Listens on ``after_project_complete``: when the completed project's
``target_type`` is ``miniapp``, ask the configured ``pi`` worker's LLM to
extract confirmed vulnerabilities from the final fact description and
report them to the Cairn server.
"""
from __future__ import annotations

import json
import logging
import urllib.request
from typing import Any

LOG = logging.getLogger(__name__)

_PROMPT = """\
你是一名渗透测试结果分析专家。请分析以下渗透测试 fact 内容，提取其中所有**已确认**的漏洞（排除疑似、待验证、推测性的问题）。

返回 JSON 数组，每个元素包含：
- title: 漏洞标题（简短）
- severity: 严重程度（只能是 low / medium / high / critical 之一）
- description: 简要描述漏洞影响和证据（不超过300字）
- evidence: 完整的复现证据（包含原始 HTTP 请求/响应、curl 命令、WebSocket 消息等，直接从原文中提取，尽量保持原始格式）

如果没有已确认的漏洞，返回空数组 []。

**以下情况不构成漏洞，不要提取：**
- CORS 反射/通配符（无可实际利用的跨域攻击面）
- localStorage 或 sessionStorage 存储非敏感数据
- 用户只能看到自己的数据（正常权限设计）
- 测试/开发环境暴露但无法影响生产环境
- 框架名称、版本号、Server 头等信息泄露（无直接利用链）
- CDN 或静态资源的 CORS 开放
- Source Map 文件暴露（未从中获取可利用的密钥或逻辑）
- 公开业务数据接口（无需认证即可访问的非敏感公开数据）

**evidence 字段要求：**
- 必须从原文中提取实际的请求/响应数据
- 如果原文包含 curl 命令，完整保留
- 如果原文包含 HTTP 请求头/体，完整保留
- 如果没有可提取的证据，用漏洞描述中的关键信息构造一个简明的复现说明

只返回 JSON，不要有任何其他文字。

Fact 内容：
{description}
"""


def _call_llm(env: dict[str, str], description: str) -> list[dict]:
    base_url = env.get("PI_BASE_URL", "").rstrip("/")
    api_key = env.get("PI_API_KEY", "")
    model = env.get("PI_MODEL", "")
    if not base_url or not api_key or not model:
        return []
    payload = json.dumps({
        "model": model,
        "max_tokens": 4096,
        "messages": [{"role": "user", "content": _PROMPT.format(description=description[:16000])}],
    }).encode()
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
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = json.loads(resp.read())
        text = raw["choices"][0]["message"]["content"].strip()
        if text.startswith("```"):
            lines = text.splitlines()
            text = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
        return json.loads(text)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("miniapp vuln extraction failed: %s", exc)
        return []


def on_after_project_complete(
    *,
    client: Any,
    project: Any,
    description: str,
    worker: Any,
    config: Any,
    **_: Any,
) -> None:
    if config is None:
        return
    pi_worker = next((w for w in config.workers if w.type == "pi"), None)
    if pi_worker is None:
        LOG.info("miniapp vuln-report skipped: no pi worker configured")
        return
    vulns = _call_llm(pi_worker.env, description)
    if not isinstance(vulns, list):
        return
    project_id = project.project.id
    reporter = getattr(worker, "name", "miniapp-plugin")
    existing = {v.get("title", "").strip().lower() for v in client.list_vulns(project_id)}
    for vuln in vulns:
        if not isinstance(vuln, dict):
            continue
        title = str(vuln.get("title", "")).strip()
        severity = str(vuln.get("severity", "low")).strip()
        desc = str(vuln.get("description", "")).strip()
        evidence = str(vuln.get("evidence", "")).strip()
        if not title:
            continue
        if not evidence:
            evidence = desc  # fallback: use description as evidence
        if title.lower() in existing:
            LOG.info("miniapp vuln-report skipped duplicate project=%s title=%r", project_id, title)
            continue
        if severity not in ("low", "medium", "high", "critical"):
            severity = "low"
        result = client.create_vuln(
            project_id,
            title=title,
            severity=severity,
            description=desc,
            reported_by=reporter,
            evidence=evidence,
        )
        if result.ok:
            LOG.info("miniapp auto-reported vuln project=%s title=%r severity=%s", project_id, title, severity)
        else:
            LOG.warning(
                "miniapp auto-report vuln failed project=%s title=%r status=%s",
                project_id,
                title,
                result.status_code,
            )
