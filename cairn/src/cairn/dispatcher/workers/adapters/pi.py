from __future__ import annotations

import json
import logging
from pathlib import PurePosixPath
from typing import Any

from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.workers.base import ActionRecord, DriverResult, WorkerDriver

LOG = logging.getLogger(__name__)


class PiDriver(WorkerDriver):
    type_name = "pi"

    def build_healthcheck(self, worker: WorkerConfig) -> list[str]:
        env = worker.env
        return self._wrap_with_models(
            worker,
            [
                "--provider",
                "cairn",
                "--model",
                env["PI_MODEL"],
                "--mode",
                "json",
                "--session-dir",
                self._session_dir(worker),
                "--no-session",
                "--no-tools",
                "-p",
                "Reply with exactly pong.",
            ],
            enable_tools=False,
        )

    def build_execute(self, worker: WorkerConfig, prompt: str, session: str | None) -> DriverResult:
        env = worker.env
        argv = [
            "--provider",
            "cairn",
            "--model",
            env["PI_MODEL"],
            "--mode",
            "json",
            "--session-dir",
            self._session_dir(worker),
        ]
        if session:
            argv.extend(["--session", session])
        argv.extend(["-p", prompt])
        return DriverResult(argv=self._wrap_with_models(worker, argv), session=session)

    def build_conclude(self, worker: WorkerConfig, prompt: str, session: str) -> list[str]:
        env = worker.env
        argv = [
            "--provider",
            "cairn",
            "--model",
            env["PI_MODEL"],
            "--mode",
            "json",
            "--session-dir",
            self._session_dir(worker),
            "--session",
            session,
            "-p",
            prompt,
        ]
        return self._wrap_with_models(worker, argv)

    def extract_session(self, session: str | None, stdout: str, stderr: str) -> str | None:
        if session:
            return session
        for event in self._iter_events(stdout):
            if event.get("type") != "session":
                continue
            session_id = event.get("id")
            if isinstance(session_id, str) and session_id:
                return session_id
        return None

    def extract_response_text(self, stdout: str, stderr: str) -> str:
        assistant_message: dict[str, Any] | None = None
        for event in self._iter_events(stdout):
            event_type = event.get("type")
            if event_type == "turn_end":
                message = event.get("message")
                if isinstance(message, dict) and message.get("role") == "assistant":
                    assistant_message = message
            elif event_type == "agent_end":
                messages = event.get("messages")
                if isinstance(messages, list):
                    for message in reversed(messages):
                        if isinstance(message, dict) and message.get("role") == "assistant":
                            assistant_message = message
                            break
        if assistant_message is None:
            return stdout
        content = assistant_message.get("content")
        if not isinstance(content, list):
            return stdout
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") != "text":
                continue
            text = item.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
        return "\n".join(parts).strip() or stdout

    def extract_usage(self, stdout: str, stderr: str) -> tuple[int, int]:
        input_tokens = 0
        output_tokens = 0
        for event in self._iter_events(stdout):
            event_type = event.get("type")
            usage = None
            if event_type == "agent_end":
                usage = event.get("usage")
            elif event_type in ("turn_end", "message_end"):
                message = event.get("message")
                if isinstance(message, dict):
                    usage = message.get("usage")
                if usage is None:
                    usage = event.get("usage")
            if isinstance(usage, dict):
                input_tokens += int(
                    usage.get("input_tokens", 0)
                    or usage.get("prompt_tokens", 0)
                    or usage.get("input", 0)
                    or 0
                )
                output_tokens += int(
                    usage.get("output_tokens", 0)
                    or usage.get("completion_tokens", 0)
                    or usage.get("output", 0)
                    or 0
                )
        return input_tokens, output_tokens

    def extract_actions(self, stdout: str, stderr: str) -> list[ActionRecord]:
        """Extract tool actions from Pi JSONL events.

        PI stdout format uses these event types:
        - tool_execution_start: {toolName, args, toolCallId}
        - tool_execution_end:   {toolCallId, toolName, result: {content: [...]}}
        - message_end/turn_end: message.content contains toolCall blocks
        - agent_end:            messages array with full history
        """
        actions: list[ActionRecord] = []
        tool_index: dict[str, int] = {}  # toolCallId -> index in actions

        for event in self._iter_events(stdout):
            event_type = event.get("type")

            # Primary: tool_execution_start (most reliable, one per tool call)
            if event_type == "tool_execution_start":
                tool_name = event.get("toolName", "unknown")
                tool_call_id = event.get("toolCallId", "")
                args = event.get("args", {})
                input_summary = _pi_summarize_input(tool_name, args)
                idx = len(actions)
                actions.append(ActionRecord(tool=tool_name, input=input_summary[:4096], _tool_id=str(tool_call_id or "")))
                if tool_call_id:
                    tool_index[tool_call_id] = idx

            # tool_execution_end: fill in the output
            elif event_type == "tool_execution_end":
                tool_call_id = event.get("toolCallId", "")
                result = event.get("result", {})
                output_text = ""
                if isinstance(result, dict):
                    content = result.get("content", [])
                    if isinstance(content, list):
                        output_text = "\n".join(
                            b.get("text", "") for b in content if isinstance(b, dict)
                        )
                    elif isinstance(content, str):
                        output_text = content
                if tool_call_id and tool_call_id in tool_index:
                    actions[tool_index[tool_call_id]].output = output_text[:4096]
                elif actions:
                    actions[-1].output = output_text[:4096]
                elif output_text:
                    tool_name = event.get("toolName", "unknown")
                    actions.append(
                        ActionRecord(
                            tool=tool_name,
                            input="",
                            output=output_text[:4096],
                            _tool_id=str(tool_call_id or ""),
                        ),
                    )

        # Fallback: if no tool_execution_start events, extract from agent_end messages
        if not actions:
            for event in self._iter_events(stdout):
                if event.get("type") != "agent_end":
                    continue
                messages = event.get("messages", [])
                if not isinstance(messages, list):
                    continue
                for msg in messages:
                    if not isinstance(msg, dict):
                        continue
                    role = msg.get("role", "")
                    content = msg.get("content", [])
                    if not isinstance(content, list):
                        continue
                    if role == "assistant":
                        for block in content:
                            if not isinstance(block, dict):
                                continue
                            if block.get("type") in ("toolCall", "tool_use"):
                                tool_name = block.get("name", "unknown")
                                tool_input = block.get("arguments", block.get("input", {}))
                                input_summary = _pi_summarize_input(tool_name, tool_input)
                                idx = len(actions)
                                tid = block.get("id", "")
                                actions.append(ActionRecord(tool=tool_name, input=input_summary[:4096], _tool_id=str(tid or "")))
                                if tid:
                                    tool_index[tid] = idx
                    elif role == "toolResult":
                        tid = msg.get("toolCallId", "")
                        result_text = ""
                        for block in content:
                            if isinstance(block, dict) and block.get("type") == "text":
                                result_text += block.get("text", "")
                        if tid and tid in tool_index:
                            actions[tool_index[tid]].output = result_text[:4096]
                        elif actions:
                            actions[-1].output = result_text[:4096]

        return actions

    def _wrap_with_models(self, worker: WorkerConfig, pi_argv: list[str], *, enable_tools: bool = True) -> list[str]:
        script = (
            'agent_dir="$1"\n'
            'models_json="$2"\n'
            "shift 2\n"
            'mkdir -p "$agent_dir"\n'
            'mkdir -p "$agent_dir/sessions"\n'
            'printf "%s" "$models_json" > "$agent_dir/models.json"\n'
            'exec env PI_CODING_AGENT_DIR="$agent_dir" pi "$@"\n'
        )
        argv = [
            "--no-extensions",
            "--no-skills",
            "--no-prompt-templates",
            "--no-themes",
            "--no-context-files",
        ]
        if enable_tools:
            argv.extend(["--tools", "read,write,edit,bash,grep,find,ls"])
        return [
            "/bin/sh",
            "-lc",
            script,
            "--",
            self._agent_dir(worker),
            self._models_json(worker),
            *argv,
            *pi_argv,
        ]

    @staticmethod
    def _agent_dir(worker: WorkerConfig) -> str:
        return str(PurePosixPath("/tmp/cairn-pi") / worker.name)

    @staticmethod
    def _session_dir(worker: WorkerConfig) -> str:
        return str(PurePosixPath(PiDriver._agent_dir(worker)) / "sessions")

    @staticmethod
    def _iter_events(stdout: str) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                events.append(payload)
        return events

    @staticmethod
    def _models_json(worker: WorkerConfig) -> str:
        env = worker.env
        model: dict[str, Any] = {
            "id": env["PI_MODEL"],
            "name": env["PI_MODEL"],
        }
        context_window = env.get("PI_MODEL_CONTEXT_WINDOW")
        if context_window:
            model["contextWindow"] = int(context_window)

        provider: dict[str, Any] = {
            "baseUrl": env["PI_BASE_URL"],
            "api": env["PI_PROVIDER_API"],
            "apiKey": env["PI_API_KEY"],
            "models": [model],
        }
        payload = {"providers": {"cairn": provider}}
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


def _pi_summarize_input(tool_name: str, tool_input: Any) -> str:
    if not isinstance(tool_input, dict):
        return str(tool_input)[:4096]
    if tool_name == "bash":
        return tool_input.get("command", str(tool_input))
    if tool_name in ("read", "write", "edit"):
        return tool_input.get("path", tool_input.get("file_path", str(tool_input)))
    if tool_name in ("grep", "find"):
        return tool_input.get("pattern", tool_input.get("query", str(tool_input)))
    try:
        return json.dumps(tool_input, ensure_ascii=False, separators=(",", ":"))[:4096]
    except (TypeError, ValueError):
        return str(tool_input)[:4096]