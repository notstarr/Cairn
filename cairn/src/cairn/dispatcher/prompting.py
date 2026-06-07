from __future__ import annotations

import json
import logging
import re
from importlib import resources
from typing import Any

LOG = logging.getLogger(__name__)


def load_prompt(group: str, name: str) -> str:
    return resources.files("cairn.dispatcher.prompts").joinpath(group).joinpath(name).read_text(encoding="utf-8")


def render_prompt(template: str, replacements: dict[str, str]) -> str:
    text = template
    for key, value in replacements.items():
        text = text.replace("{" + key + "}", value)
    leftover = re.findall(r'\{(\w+)\}', text)
    if leftover:
        LOG.warning("unresolved placeholders in prompt: %s", leftover)
    return text


def build_rules(group: str, phase: str) -> str:
    """Assemble phase-specific rules block.

    - VULN rules (lightweight): injected for bootstrap, explore, and conclude phases.
    - VULN review rules: injected for reason phase (only when pending vulns exist).
    """
    parts: list[str] = []

    if phase in ("bootstrap", "explore", "bootstrap_conclude", "explore_conclude"):
        try:
            parts.append(load_prompt(group, "_vuln_rules.md"))
        except FileNotFoundError:
            pass
    elif phase == "reason":
        try:
            parts.append(load_prompt(group, "_vuln_review_rules.md"))
        except FileNotFoundError:
            pass

    return "\n\n".join(parts)


def format_pending_vulns(vulns: list[dict]) -> str:
    """Format pending vulns for injection into reason prompt."""
    if not vulns:
        return "(no pending vulnerabilities to review)"
    lines: list[str] = []
    for v in vulns:
        vid = v.get("id", "?")
        title = v.get("title", "")
        severity = v.get("severity", "")
        desc = v.get("description", "")
        evidence = v.get("evidence", "")
        lines.append(f"- **{vid}** [{severity}] {title}")
        if desc:
            lines.append(f"  Description: {desc}")
        if evidence:
            lines.append(f"  Evidence: {evidence}")
    return "\n".join(lines)


def format_confirmed_vulns(vulns: list[dict]) -> str:
    """Format confirmed vulns for reason planning phase."""
    if not vulns:
        return "(no confirmed vulnerabilities)"
    lines: list[str] = []
    for v in vulns:
        vid = v.get("id", "?")
        title = v.get("title", "")
        severity = v.get("severity", "")
        desc = v.get("description", "")
        review_reason = v.get("review_reason", "")
        lines.append(f"- **{vid}** [{severity}] {title}")
        if desc:
            lines.append(f"  Description: {desc}")
        if review_reason:
            lines.append(f"  Review: {review_reason}")
    return "\n".join(lines)


def format_fact_ids(fact_ids: list[str]) -> str:
    return format_json_block(fact_ids)


def format_open_intents(intents: list[dict[str, Any]]) -> str:
    return format_json_block(intents)


def format_hints(hints: list[dict[str, Any]]) -> str:
    return format_json_block(hints)


def format_json_block(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
