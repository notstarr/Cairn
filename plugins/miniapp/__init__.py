"""Miniapp plugin entry point.

Side-effects on import:
- registers the ``miniapp`` worker type
- registers the ``MiniappDriver``
- registers ``before_task_execute`` and ``after_project_complete`` hooks
"""
from __future__ import annotations

import logging

from cairn.dispatcher import hooks
from cairn.dispatcher.config import register_worker_type
from cairn.dispatcher.workers.registry import register_driver

from .driver import MiniappDriver
from .container_setup import on_before_task_execute
from .vuln_extractor import on_after_project_complete
from .worker_filter import accept_worker

LOG = logging.getLogger(__name__)

# Same env requirements as plain claudecode.
register_worker_type(
    "miniapp",
    (
        "ANTHROPIC_MODEL",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_AUTH_TOKEN",
    ),
)
register_driver(MiniappDriver())
hooks.register("before_task_execute", on_before_task_execute)
hooks.register("after_project_complete", on_after_project_complete)
hooks.register("accept_worker", accept_worker)
LOG.info("miniapp plugin loaded")
