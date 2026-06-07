"""Lightweight hook registry for plugin-style extensions.

Plugins register callables for known events. Core dispatcher code emits events
at well-defined extension points without knowing about specific plugins.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

LOG = logging.getLogger(__name__)

_hooks: dict[str, list[Callable[..., Any]]] = {}


def register(event: str, fn: Callable[..., Any]) -> None:
    _hooks.setdefault(event, []).append(fn)


def emit(event: str, **kwargs: Any) -> None:
    for fn in _hooks.get(event, []):
        try:
            fn(**kwargs)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("hook %s in %s raised: %s", event, fn, exc)


def all_pass(event: str, **kwargs: Any) -> bool:
    """Run filter callbacks and return True only if every callback returns True.

    A callback that raises is treated as a pass (best-effort).
    """
    for fn in _hooks.get(event, []):
        try:
            if not fn(**kwargs):
                return False
        except Exception as exc:  # noqa: BLE001
            LOG.warning("filter %s in %s raised: %s", event, fn, exc)
    return True


def clear() -> None:
    _hooks.clear()
