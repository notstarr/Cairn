from __future__ import annotations

import json
import re
from typing import Any

from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.workers.adapters._curl import build_verbose_curl_healthcheck, expand_env, render_curl_command
from cairn.dispatcher.workers.base import ActionRecord, DriverResult, SeedSessionDriver


ANTHROPIC_VERSION = "2023-06-01"


class ClaudeCodeDriver(SeedSessionDriver):
    type_name = "claudecode"

    def build_healthcheck(self, worker: WorkerConfig) -> list[str]:
        env = worker.env
        return [
            "curl",
            "-sS",
            "--fail",
            "-o",
            "/dev/null",
            f"{env['ANTHROPIC_BASE_URL']}/v1/messages",
            "-H",
            f"Authorization: Bearer {env['ANTHROPIC_AUTH_TOKEN']}",
            "-H",
            f"anthropic-version: {ANTHROPIC_VERSION}",
            "-H",
            "content-type: application/json",
            "-d",
            (
                '{"model":"'
                + env["ANTHROPIC_MODEL"]
                + '","max_tokens":10,"messages":[{"role":"user","content":"ping"}]}'
            ),
        ]

    def build_startup_healthcheck(self, worker: WorkerConfig) -> list[str]:
        env = worker.env
        return build_verbose_curl_healthcheck(
            f"{env['ANTHROPIC_BASE_URL']}/v1/messages",
            headers=[
                "-H",
                f"Authorization: Bearer {env['ANTHROPIC_AUTH_TOKEN']}",
                "-H",
                f"anthropic-version: {ANTHROPIC_VERSION}",
                "-H",
                "content-type: application/json",
            ],
            payload=(
                '{"model":"'
                + env["ANTHROPIC_MODEL"]
                + '","max_tokens":10,"messages":[{"role":"user","content":"ping"}]}'
            ),
        )

    def describe_startup_healthcheck(self, worker: WorkerConfig) -> str:
        env = worker.env
        return render_curl_command(
            f"{env['ANTHROPIC_BASE_URL']}/v1/messages",
            headers=[
                "-H",
                expand_env("Authorization: Bearer $ANTHROPIC_AUTH_TOKEN"),
                "-H",
                f"anthropic-version: {ANTHROPIC_VERSION}",
                "-H",
                "content-type: application/json",
            ],
            payload=(
                '{"model":"'
                + env["ANTHROPIC_MODEL"]
                + '","max_tokens":10,"messages":[{"role":"user","content":"ping"}]}'
            ),
        )

    def build_execute(self, worker: WorkerConfig, prompt: str, session: str | None) -> DriverResult:
        assert session is not None
        return DriverResult(
            argv=[
                "claude",
                "--session-id",
                session,
                "--dangerously-skip-permissions",
                "--output-format",
                "stream-json",
                "--verbose",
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
            "--dangerously-skip-permissions",
            "--output-format",
            "stream-json",
            "--verbose",
            "-p",
            "--",
            prompt,
        ]

    def extract_response_text(self, stdout: str, stderr: str) -> str:
        """Extract final response text from stream-json JSONL output."""
        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("type") == "result":
                result_text = obj.get("result")
                if isinstance(result_text, str):
                    return result_text
        # Fallback: try to find any result event scanning forward
        for line in stdout.splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("type") == "result" and "result" in obj:
                result_text = obj.get("result")
                if isinstance(result_text, str):
                    return result_text
        # Final fallback: strip JSONL lines and return raw text
        return stdout

    def extract_usage(self, stdout: str, stderr: str) -> tuple[int, int]:
        """Extract token usage from stream-json JSONL output (best-effort)."""
        combined = stdout + "\n" + stderr
        input_tokens = 0
        output_tokens = 0
        # Try structured result event first (stream-json format)
        for line in reversed(combined.splitlines()):
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("type") == "result" and "usage" in obj:
                usage = obj["usage"]
                if isinstance(usage, dict):
                    input_tokens = int(usage.get("input_tokens", 0) or 0)
                    output_tokens = int(usage.get("output_tokens", 0) or 0)
                    return input_tokens, output_tokens
        # Fallback: any JSON with usage field
        for line in combined.splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(obj, dict) and "usage" in obj:
                usage = obj["usage"]
                if isinstance(usage, dict):
                    input_tokens += int(usage.get("input_tokens", 0) or 0)
                    output_tokens += int(usage.get("output_tokens", 0) or 0)
                    return input_tokens, output_tokens
        # Fallback: regex patterns from stderr
        m_in = re.search(r"(?:input[_ ]tokens|tokens[_ ]in)[:\s]+(\d[\d,]*)", combined, re.IGNORECASE)
        m_out = re.search(r"(?:output[_ ]tokens|tokens[_ ]out)[:\s]+(\d[\d,]*)", combined, re.IGNORECASE)
        if m_in:
            input_tokens = int(m_in.group(1).replace(",", ""))
        if m_out:
            output_tokens = int(m_out.group(1).replace(",", ""))
        return input_tokens, output_tokens

    def extract_actions(self, stdout: str, stderr: str) -> list[ActionRecord]:
        """Extract tool actions from stream-json JSONL output.

        Handles both complete-object format and streaming-delta format:
        - Complete: {"type":"assistant","message":{"content":[{"type":"tool_use",...}]}}
        - Streaming: content_block_start/content_block_delta/content_block_stop events
        - Tool results: {"type":"tool_result",...} or {"type":"tool","tool_use_id":...}
        """
        actions: list[ActionRecord] = []
        events = _parse_jsonl(stdout)

        # === Approach 1: streaming delta reassembly ===
        tool_results: dict[str, str] = {}
        # Pending tool_use blocks being assembled from streaming events
        pending_tools: dict[int, dict[str, Any]] = {}  # index -> {id, name, input_json}

        for ev in events:
            ev_type = ev.get("type")

            # content_block_start with tool_use
            if ev_type == "content_block_start":
                block = ev.get("content_block", {})
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    idx = ev.get("index", 0)
                    pending_tools[idx] = {
                        "id": block.get("id", ""),
                        "name": block.get("name", "unknown"),
                        "input_json": "",
                    }

            # content_block_delta with input_json_delta
            elif ev_type == "content_block_delta":
                delta = ev.get("delta", {})
                if isinstance(delta, dict) and delta.get("type") == "input_json_delta":
                    idx = ev.get("index", 0)
                    if idx in pending_tools:
                        pending_tools[idx]["input_json"] += delta.get("partial_json", "")

            # content_block_stop — finalize the tool_use
            elif ev_type == "content_block_stop":
                idx = ev.get("index", 0)
                if idx in pending_tools:
                    tool_info = pending_tools.pop(idx)
                    tool_input = {}
                    try:
                        tool_input = json.loads(tool_info["input_json"]) if tool_info["input_json"] else {}
                    except json.JSONDecodeError:
                        pass
                    input_summary = _summarize_tool_input(tool_info["name"], tool_input)
                    actions.append(ActionRecord(
                        tool=tool_info["name"],
                        input=input_summary[:4096],
                        output="",  # filled in below
                        _tool_id=tool_info["id"],
                    ))

            # Tool result events (multiple possible formats)
            elif ev_type == "tool_result" and "tool_use_id" in ev:
                tid = ev["tool_use_id"]
                content = ev.get("content", "")
                if isinstance(content, list):
                    content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
                tool_results[tid] = str(content)[:4096]
            elif ev_type == "tool" and "tool_use_id" in ev:
                tid = ev["tool_use_id"]
                content = ev.get("content", "")
                if isinstance(content, list):
                    content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
                tool_results[tid] = str(content)[:4096]

        # === Approach 2: complete assistant message objects (fallback) ===
        if not actions:
            for ev in events:
                if ev.get("type") not in ("assistant", "message_start"):
                    continue
                message = ev.get("message", {})
                if not isinstance(message, dict) or message.get("role") != "assistant":
                    continue
                content = message.get("content")
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    tool_name = block.get("name", "unknown")
                    tool_input = block.get("input", {})
                    tool_id = block.get("id", "")
                    input_summary = _summarize_tool_input(tool_name, tool_input)
                    actions.append(ActionRecord(
                        tool=tool_name,
                        input=input_summary[:4096],
                        output=tool_results.get(tool_id, ""),
                        _tool_id=tool_id,
                    ))

        # Backfill tool results into actions
        for action in actions:
            if not action.output and hasattr(action, "_tool_id") and action._tool_id in tool_results:
                action.output = tool_results[action._tool_id]

        return actions


def _parse_jsonl(text: str) -> list[dict[str, Any]]:
    """Parse JSONL text into list of dicts, skipping invalid lines."""
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


def _summarize_tool_input(tool_name: str, tool_input: Any) -> str:
    """Create a concise summary of tool input."""
    if not isinstance(tool_input, dict):
        return str(tool_input)[:4096]
    if tool_name == "Bash":
        return tool_input.get("command", "")
    if tool_name in ("Read", "Write", "Edit"):
        path = tool_input.get("file_path", tool_input.get("path", ""))
        if tool_name == "Read":
            return path
        if tool_name == "Write":
            content = tool_input.get("content", "")
            return f"{path} ({len(content)} chars)"
        # Edit
        old = tool_input.get("old_string", "")[:80]
        return f"{path} (edit: {old!r}...)"
    if tool_name in ("Glob", "Grep"):
        return tool_input.get("pattern", tool_input.get("query", str(tool_input)))
    if tool_name == "WebFetch":
        return tool_input.get("url", str(tool_input))
    # Generic: compact JSON
    try:
        return json.dumps(tool_input, ensure_ascii=False, separators=(",", ":"))[:4096]
    except (TypeError, ValueError):
        return str(tool_input)[:4096]
