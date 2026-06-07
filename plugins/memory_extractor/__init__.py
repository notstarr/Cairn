"""Memory extraction plugin (manual mode).

Automatic extraction on project end has been intentionally disabled.
Memory generation is now triggered by explicit user feedback on graph nodes.
"""
from __future__ import annotations

import json
import logging
import urllib.request
from typing import Any

LOG = logging.getLogger(__name__)

_PROMPT = """\
你是一名渗透测试复盘专家。请分析以下渗透测试项目的目标和执行过程中的所有事实记录，提取**踩过的坑和实战教训**。

核心要求：
- 只提取"下次测同类系统能立刻用得上"的教训，不要泛泛而谈
- 重点关注：
  1. **死胡同识别**：哪些看似可行的攻击路径实际走不通？为什么？下次如何快速判断跳过？
  2. **升级失败原因**：哪些漏洞尝试升级严重等级但失败了？根本原因是什么？
  3. **绕过成功/失败**：具体绕过了什么、或者被什么机制拦住了？
  4. **高效路径**：哪些方法直接产出了有效漏洞？同类系统应该优先尝试什么？
- 每条教训格式：先说结论（1句），再说原因和判断依据（1-2句）
- 不要包含具体的 URL、IP、密钥、token 等目标特有信息，但可以保留接口路径模式（如 /admin/*、/api/v1/settings/* 等）
- 不超过 8 条，宁缺毋滥，没有真正的坑就返回空数组

返回 JSON 数组，每个元素是一个字符串。只返回 JSON，不要有任何其他文字。

## 项目目标
{goal}

## 执行过程与发现
{facts}
"""


def _call_llm(env: dict[str, str], goal: str, facts: str) -> list[str]:
    base_url = env.get("PI_BASE_URL", "").rstrip("/")
    api_key = env.get("PI_API_KEY", "")
    model = env.get("PI_MODEL", "")
    if not base_url or not api_key or not model:
        return []
    prompt_text = _PROMPT.format(goal=goal[:2000], facts=facts[:12000])
    payload = json.dumps({
        "model": model,
        "max_tokens": 4096,
        "messages": [{"role": "user", "content": prompt_text}],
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
        result = json.loads(text)
        if isinstance(result, list):
            return [str(item).strip() for item in result if isinstance(item, str) and item.strip()]
        return []
    except Exception as exc:  # noqa: BLE001
        LOG.warning("memory extraction LLM call failed: %s", exc)
        return []


def on_project_end(
    *,
    client: Any,
    project: Any,
    config: Any,
    **_: Any,
) -> None:
    """Extract reusable memories from completed/stopped project facts."""
    if config is None:
        return

    pi_worker = next((w for w in config.workers if w.type == "pi"), None)
    if pi_worker is None:
        LOG.debug("memory_extractor skipped: no pi worker configured")
        return

    project_id = project.project.id

    # Collect goal and facts
    goal = ""
    facts_parts = []
    for fact in project.facts:
        if fact.id == "goal":
            goal = fact.description or ""
        elif fact.description:
            facts_parts.append(f"[{fact.id}] {fact.description}")

    # Include intent descriptions — they contain attempt details and failure reasons
    for intent in project.intents:
        if intent.description and intent.concluded_at:
            facts_parts.append(f"[intent:{intent.id}] {intent.description}")

    if not facts_parts:
        LOG.debug("memory_extractor skipped: no facts for project=%s", project_id)
        return

    facts_text = "\n\n".join(facts_parts)
    memories = _call_llm(pi_worker.env, goal, facts_text)

    if not memories:
        LOG.info("memory_extractor: no memories extracted for project=%s", project_id)
        return

    saved = 0
    for content in memories:
        try:
            result = client.create_memory(
                scope="project",
                content=content,
                source=f"auto:{project_id}",
                project_id=project_id,
            )
            if result.ok:
                saved += 1
        except Exception:
            LOG.debug("memory_extractor: failed to save memory for project=%s", project_id, exc_info=True)

    LOG.info("memory_extractor: saved %d memories for project=%s", saved, project_id)


LOG.info("memory_extractor plugin loaded: auto extraction disabled (manual feedback mode)")
