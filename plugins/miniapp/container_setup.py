"""Container setup hook for the miniapp plugin.

Listens on ``before_task_execute`` and injects the miniapp AGENTS.md and
.mcp.json into the worker container for jobs whose project target_type is
``miniapp``.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

LOG = logging.getLogger(__name__)

_PLUGIN_DIR = Path(__file__).parent
_AGENTS_SRC = _PLUGIN_DIR / "AGENTS.md"
_MCP_SRC = _PLUGIN_DIR / "mcp_config.json"

AGENTS_DEST = "/home/kali/workspace/AGENTS.md"
MCP_DEST = "/home/kali/workspace/.mcp.json"


def on_before_task_execute(
    *,
    container_manager: Any,
    container_name: str,
    target_type: str,
    worker: Any | None = None,
    project_id: str | None = None,
    **_: Any,
) -> None:
    if target_type != "miniapp":
        return
    if not _AGENTS_SRC.exists() or not _MCP_SRC.exists():
        LOG.warning("miniapp plugin assets missing under %s", _PLUGIN_DIR)
        return
    agents_text = _AGENTS_SRC.read_text(encoding="utf-8")
    mcp_text = _MCP_SRC.read_text(encoding="utf-8")
    container_manager.write_text_file(container_name, AGENTS_DEST, agents_text)
    container_manager.write_text_file(container_name, MCP_DEST, mcp_text)
    # put_archive creates intermediate dir entries (uid=0) that reset
    # /home/kali ownership; restore it after writes.
    container_manager.fix_home_ownership(container_name)
    LOG.info("miniapp: injected AGENTS.md + .mcp.json into container=%s", container_name)
