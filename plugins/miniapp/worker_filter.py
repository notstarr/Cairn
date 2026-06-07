"""Worker selection filter for miniapp.

Rules:
- ``target_type == "miniapp"`` projects are accepted only by ``type == "miniapp"``
  workers (so the First MCP and miniapp AGENTS get injected).
- ``type == "miniapp"`` workers are *only* used for miniapp projects (they would
  otherwise inject First MCP into unrelated web jobs).
- ``reason`` task is excluded — reason runs on ``pi`` workers regardless of
  target_type, so leave it untouched.
"""
from __future__ import annotations

from typing import Any


def accept_worker(
    *,
    worker: Any,
    task_type: str,
    target_type: str | None,
    **_: Any,
) -> bool:
    if task_type == "reason":
        return True
    is_miniapp_project = target_type == "miniapp"
    is_miniapp_worker = getattr(worker, "type", None) == "miniapp"
    if is_miniapp_project and not is_miniapp_worker:
        return False
    if is_miniapp_worker and not is_miniapp_project:
        return False
    return True
