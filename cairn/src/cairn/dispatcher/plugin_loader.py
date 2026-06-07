"""Plugin loader.

Discovers and imports plugins from a directory (default: /cairn/plugins) so
they can register their drivers and hooks before the dispatcher starts.

Each plugin is a directory containing an ``__init__.py`` that performs the
registration as a side effect of import.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import sys
from pathlib import Path

LOG = logging.getLogger(__name__)

DEFAULT_PLUGIN_DIR = Path(os.environ.get("CAIRN_PLUGIN_DIR", "/cairn/plugins"))


def load_plugins(plugin_dir: Path | None = None) -> list[str]:
    base = plugin_dir or DEFAULT_PLUGIN_DIR
    if not base.exists() or not base.is_dir():
        LOG.info("no plugin dir at %s, skipping", base)
        return []
    loaded: list[str] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir() or child.name.startswith((".", "_")):
            continue
        init_file = child / "__init__.py"
        if not init_file.exists():
            continue
        module_name = f"cairn_plugin_{child.name}"
        # Register as a package so relative imports inside the plugin work.
        spec = importlib.util.spec_from_file_location(
            module_name,
            init_file,
            submodule_search_locations=[str(child)],
        )
        if spec is None or spec.loader is None:
            LOG.warning("could not build spec for plugin %s", child)
            continue
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            loaded.append(child.name)
            LOG.info("loaded plugin %s", child.name)
        except Exception as exc:  # noqa: BLE001
            sys.modules.pop(module_name, None)
            LOG.error("failed to load plugin %s: %s", child.name, exc)
    return loaded
