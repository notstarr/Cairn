from __future__ import annotations

from cairn.dispatcher.workers.adapters import ClaudeCodeDriver, CodexDriver, MockDriver, OpenCodeAiDriver, PiDriver
from cairn.dispatcher.workers.base import WorkerDriver


DRIVERS: dict[str, WorkerDriver] = {
    "claudecode": ClaudeCodeDriver(),
    "codex": CodexDriver(),
    "opencode_ai": OpenCodeAiDriver(),
    "pi": PiDriver(),
    "mock": MockDriver(),
}


def get_driver(name: str) -> WorkerDriver:
    return DRIVERS[name]


def register_driver(driver: WorkerDriver) -> None:
    """Register an external driver (used by plugins)."""
    DRIVERS[driver.type_name] = driver
