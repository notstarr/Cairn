"""Universal vulnerability reporter plugin.

Listens on ``after_project_complete``: scans all fact descriptions for
structured ## VULN sections and reports them to the Cairn server with full
evidence (HTTP request/response).

Works for all project types (web, miniapp, etc.).
"""
from __future__ import annotations

import logging
import re
from typing import Any

from cairn.dispatcher import hooks

LOG = logging.getLogger(__name__)

# Pattern to extract ## VULN sections from fact descriptions
_VULN_SECTION_RE = re.compile(
    r"## VULN:\s*(.+?)\n"
    r"Severity:\s*(critical|high|medium|low)\n"
    r"Description:\s*(.+?)\n"
    r"Evidence:\s*\n```http\n(.*?)```"
    r"(?:\nResponse.*?:\s*\n```http\n(.*?)```)?",
    re.DOTALL | re.IGNORECASE,
)


def _extract_vulns_from_text(text: str) -> list[dict]:
    """Extract structured vuln data from text containing ## VULN sections."""
    vulns = []
    for match in _VULN_SECTION_RE.finditer(text):
        title = match.group(1).strip()
        severity = match.group(2).strip().lower()
        desc = match.group(3).strip()
        request = match.group(4).strip() if match.group(4) else ""
        response = match.group(5).strip() if match.group(5) else ""

        evidence = ""
        if request:
            evidence = f"Request:\n{request}"
        if response:
            evidence += f"\n\nResponse:\n{response}"

        if title and severity in ("critical", "high", "medium", "low"):
            vulns.append({
                "title": title,
                "severity": severity,
                "description": desc,
                "evidence": evidence,
            })
    return vulns


def on_after_project_complete(
    *,
    client: Any,
    project: Any,
    description: str = "",
    worker: Any = None,
    config: Any = None,
    **_: Any,
) -> None:
    """Called after a project completes. Scan all facts for ## VULN sections."""
    project_id = project.project.id

    # Collect all text to scan: facts + complete description
    texts_to_scan = []
    for fact in project.facts:
        if fact.description and "## VULN" in fact.description:
            texts_to_scan.append(fact.description)
    if description and "## VULN" in description:
        texts_to_scan.append(description)

    if not texts_to_scan:
        return

    # Extract vulns from all facts
    all_vulns: list[dict] = []
    for text in texts_to_scan:
        all_vulns.extend(_extract_vulns_from_text(text))

    if not all_vulns:
        return

    # Get existing vulns for dedup
    existing = {v.get("title", "").strip().lower() for v in client.list_vulns(project_id)}
    reporter = getattr(worker, "name", "auto")

    for vuln in all_vulns:
        title = vuln["title"]
        if title.lower() in existing:
            LOG.info("vuln_reporter skipped duplicate project=%s title=%r", project_id, title)
            continue

        result = client.create_vuln(
            project_id,
            title=title,
            severity=vuln["severity"],
            description=vuln["description"],
            reported_by=reporter,
            evidence=vuln["evidence"],
        )
        if result.ok:
            LOG.info("vuln_reporter auto-reported project=%s title=%r severity=%s", project_id, title, vuln["severity"])
            existing.add(title.lower())
        else:
            LOG.warning("vuln_reporter failed project=%s title=%r: %s", project_id, title, result.status_code)


# Register hooks
hooks.register("after_project_complete", on_after_project_complete)
hooks.register("after_project_stop", on_after_project_complete)
LOG.info("vuln_reporter plugin loaded: listening on after_project_complete, after_project_stop")
