"""Miniapp-specific Claude Code driver.

Wraps the upstream ``ClaudeCodeDriver`` and injects:
- ``--mcp-config`` pointing at the container-side miniapp .mcp.json (First MCP)
- ``--append-system-prompt`` with miniapp/Kali-aware guidance
"""
from __future__ import annotations

from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.workers.adapters.claudecode import ClaudeCodeDriver
from cairn.dispatcher.workers.base import DriverResult


_SYSTEM_PROMPT = (
    "你在 Kali 容器里运行，拥有 bash 能力（curl/nuclei/ffuf/nmap/sqlmap 等），"
    "并挂载了 First 小程序渗透测试 MCP 工具。实际可用的工具以容器内 AGENTS.md 为准，"
    "不要调用 AGENTS.md 未描述的工具。\n"
    "以下情况不构成漏洞，不要上报："
    "CORS 反射/通配符（无可利用子域）、"
    "localStorage 存非敏感数据、"
    "用户本人数据可见、"
    "测试环境暴露但无法影响生产、"
    "框架/版本号泄露、"
    "CDN 静态资源 CORS、"
    "Source Map（未获取可利用密钥）、"
    "公开业务数据接口。"
)

_MCP_PATH = "/home/kali/workspace/.mcp.json"


class MiniappDriver(ClaudeCodeDriver):
    """Claude Code driver variant tailored for WeChat miniapp testing."""

    type_name = "miniapp"

    def build_execute(self, worker: WorkerConfig, prompt: str, session: str | None) -> DriverResult:
        assert session is not None
        return DriverResult(
            argv=[
                "claude",
                "--session-id",
                session,
                "--append-system-prompt",
                _SYSTEM_PROMPT,
                "--mcp-config",
                _MCP_PATH,
                "--dangerously-skip-permissions",
                "-p",
                "--",
                prompt,
            ],
            session=session,
        )

    def build_conclude(self, worker: WorkerConfig, prompt: str, session: str) -> list[str]:
        return [
            "claude",
            "-r",
            session,
            "--append-system-prompt",
            _SYSTEM_PROMPT,
            "--mcp-config",
            _MCP_PATH,
            "--dangerously-skip-permissions",
            "-p",
            "--",
            prompt,
        ]
