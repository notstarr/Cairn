from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Any

from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.workers.base import ActionRecord, DriverResult, WorkerDriver


class OpenCodeAiDriver(WorkerDriver):
    """Worker driver for the official anomalyco/opencode CLI.

    The official CLI provides a clear permission model and JSON event output
    for non-interactive runs.
    """

    type_name = "opencode_ai"
    _SESSION_RE = re.compile(r"(?:session(?:ID|_id| id)?|id)\D+([0-9a-fA-F-]{8,})", re.IGNORECASE)

    def build_healthcheck(self, worker: WorkerConfig) -> list[str]:
        env = worker.env
        base_url = env["OPENCODE_BASE_URL"].rstrip("/")
        api_key = env["OPENCODE_API_KEY"]
        model = env["OPENCODE_MODEL"]
        return [
            "curl",
            "-sS",
            "--fail",
            "-o",
            "/dev/null",
            f"{base_url}/chat/completions",
            "-H",
            f"Authorization: Bearer {api_key}",
            "-H",
            "Content-Type: application/json",
            "-d",
            json.dumps({
                "model": model,
                "max_tokens": 10,
                "messages": [{"role": "user", "content": "ping"}],
            }),
        ]

    def build_execute(self, worker: WorkerConfig, prompt: str, session: str | None) -> DriverResult:
        return DriverResult(argv=self._wrap(worker, prompt=prompt, session=session), session=session)

    def build_conclude(self, worker: WorkerConfig, prompt: str, session: str) -> list[str]:
        return self._wrap(worker, prompt=prompt, session=session)

    def extract_session(self, session: str | None, stdout: str, stderr: str) -> str | None:
        if session:
            return session
        for event in self._iter_events(f"{stdout}\n{stderr}"):
            found = _find_first_key(event, {"sessionID", "sessionId", "session_id", "session"})
            if isinstance(found, str) and found:
                return found
            if isinstance(found, dict):
                for key in ("id", "sessionID", "sessionId", "session_id"):
                    value = found.get(key)
                    if isinstance(value, str) and value:
                        return value
        match = self._SESSION_RE.search(f"{stdout}\n{stderr}")
        return match.group(1) if match else None

    def extract_response_text(self, stdout: str, stderr: str) -> str:
        text_parts: list[str] = []
        fallback_parts: list[str] = []
        for event in self._iter_events(f"{stdout}\n{stderr}"):
            event_type = str(event.get("type", "")).lower()
            contract_text = _find_contract_text(event)
            if contract_text:
                text_parts.append(contract_text)
                continue
            if "error" in event_type:
                message = _stringify(_find_first_key(event, {"message", "error"}))
                if message:
                    fallback_parts.append(message)
            if _is_tool_event(event):
                continue
            text = _extract_assistant_text(event)
            if text:
                text_parts.append(text)
            elif event_type in {"message", "assistant", "text", "result", "response"} or "message" in event_type:
                text = _extract_text(event)
                if text:
                    text_parts.append(text)
            elif "part" in event_type or "delta" in event_type:
                text = _extract_text(event)
                if text:
                    text_parts.append(text)
        if text_parts:
            return "\n".join(_dedupe_consecutive(text_parts)).strip()
        plain_lines = [line for line in stdout.splitlines() if line.strip() and not line.lstrip().startswith("{")]
        if plain_lines:
            return "\n".join(plain_lines).strip()
        return "\n".join(fallback_parts).strip()

    def extract_usage(self, stdout: str, stderr: str) -> tuple[int, int]:
        input_tokens = 0
        output_tokens = 0
        for event in self._iter_events(f"{stdout}\n{stderr}"):
            for usage in _find_usage_dicts(event):
                input_tokens += _coerce_int(usage.get("input_tokens", usage.get("prompt_tokens", usage.get("input", 0))))
                output_tokens += _coerce_int(usage.get("output_tokens", usage.get("completion_tokens", usage.get("output", 0))))
        return input_tokens, output_tokens

    def extract_actions(self, stdout: str, stderr: str) -> list[ActionRecord]:
        actions: list[ActionRecord] = []
        tool_index: dict[str, int] = {}
        for event in self._iter_events(f"{stdout}\n{stderr}"):
            tool_name = _extract_tool_name(event)
            if tool_name:
                tool_id = _extract_tool_id(event)
                inline_output = _extract_tool_output(event)
                action = ActionRecord(
                    tool=tool_name,
                    input=_summarize_tool_input(event)[:4096],
                    output=inline_output[:4096] if inline_output else "",
                    _tool_id=tool_id or "",
                )
                if tool_id:
                    tool_index[tool_id] = len(actions)
                actions.append(action)
                continue

            result_tool_id = _extract_tool_result_id(event)
            if result_tool_id and result_tool_id in tool_index:
                actions[tool_index[result_tool_id]].output = _extract_text(event)[:4096]
                continue
            if _looks_like_tool_result(event) and actions:
                actions[-1].output = _extract_text(event)[:4096]

        return _dedupe_actions(actions)

    def _wrap(self, worker: WorkerConfig, *, prompt: str, session: str | None) -> list[str]:
        env = worker.env
        provider_id = env.get("OPENCODE_PROVIDER_ID", "cairn")
        model = env["OPENCODE_MODEL"]
        base_url = env["OPENCODE_BASE_URL"].rstrip("/")
        context_window = int(env.get("OPENCODE_CONTEXT_WINDOW", "200000"))
        output_tokens = int(env.get("OPENCODE_OUTPUT_TOKENS", "50000"))
        config = {
            "$schema": "https://opencode.ai/config.json",
            "autoupdate": False,
            "share": "disabled",
            "model": f"{provider_id}/{model}",
            "small_model": f"{provider_id}/{model}",
            "permission": "allow",
            "provider": {
                provider_id: {
                    "npm": env.get("OPENCODE_PROVIDER_NPM", "@ai-sdk/openai-compatible"),
                    "name": provider_id,
                    "options": {
                        "baseURL": base_url,
                        "apiKey": "{env:OPENCODE_API_KEY}",
                        "timeout": int(env.get("OPENCODE_PROVIDER_TIMEOUT_MS", "600000")),
                    },
                    "models": {
                        model: {
                            "name": model,
                            "limit": {"context": context_window, "output": output_tokens},
                        }
                    },
                }
            },
        }
        data_dir = str(PurePosixPath("/tmp/cairn-opencode-ai") / worker.name)
        config_json = json.dumps(config, ensure_ascii=True, separators=(",", ":"))
        script = f'''data_dir="$1"
config_json="$2"
session_id="$3"
prompt="$4"
shift 4
workspace_dir="/home/kali/workspace"
mkdir -p "$data_dir/config" "$data_dir/home" "$data_dir/npm-cache" "$data_dir/xdg-config" "$data_dir/xdg-data" "$workspace_dir"
cd "$workspace_dir" || exit 1
rm -f AGENTS.md CLAUDE.md 2>/dev/null || true
rm -rf .opencode .claude .agents 2>/dev/null || true
export OPENCODE_CONFIG_CONTENT="$config_json"
export OPENCODE_DISABLE_AUTOUPDATE=1
export OPENCODE_DISABLE_PRUNE=1
export OPENCODE_DISABLE_CLAUDE_CODE=1
export OPENCODE_DISABLE_CLAUDE_CODE_PROMPT=1
export OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=1
export OPENCODE_CONFIG_DIR="$data_dir/config"
export XDG_CONFIG_HOME="$data_dir/xdg-config"
export XDG_DATA_HOME="$data_dir/xdg-data"
export NPM_CONFIG_CACHE="$data_dir/npm-cache"
export HOME="$data_dir/home"
set -- opencode run --dangerously-skip-permissions --format json --dir "$workspace_dir" --model "{provider_id}/{model}" --agent build
if [ -n "$session_id" ]; then
  set -- "$@" --session "$session_id"
fi
stdout_file="$(mktemp)"
fifo_file="$(mktemp -u)"
mkfifo "$fifo_file"
tee "$stdout_file" < "$fifo_file" &
tee_pid="$!"
"$@" "$prompt" > "$fifo_file"
status="$?"
wait "$tee_pid" 2>/dev/null || true
rm -f "$fifo_file"
python3 - "$stdout_file" "$XDG_DATA_HOME/opencode/opencode.db" "$session_id" <<'PY' || true
import json
import re
import sqlite3
import sys

stdout_file, db_path, session_id = sys.argv[1:4]
try:
    stdout = open(stdout_file, encoding="utf-8", errors="ignore").read()
except OSError:
    stdout = ""
if not session_id:
    matches = re.findall(r'"sessionID":"([^"]+)"', stdout)
    session_id = matches[-1] if matches else ""
if not session_id:
    raise SystemExit(0)
try:
    conn = sqlite3.connect(db_path)
except sqlite3.Error:
    raise SystemExit(0)
try:
    rows = conn.execute(
        """
        SELECT p.data
        FROM part p
        JOIN message m ON m.id = p.message_id
        WHERE p.session_id = ?
          AND json_extract(m.data, '$.role') = 'assistant'
          AND json_extract(p.data, '$.type') = 'text'
        ORDER BY p.time_created
        """,
        (session_id,),
    ).fetchall()
except sqlite3.Error:
    rows = []
for (data,) in rows:
    try:
        part = json.loads(data)
    except (TypeError, json.JSONDecodeError):
        continue
    print(json.dumps({{"type": "message", "sessionID": session_id, "part": part}}, ensure_ascii=False))
PY
rm -f "$stdout_file"
exit "$status"
'''
        return [
            "/bin/sh",
            "-lc",
            script,
            "--",
            data_dir,
            config_json,
            session or "",
            prompt,
        ]

    @staticmethod
    def _iter_events(text: str) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for line in text.splitlines():
            line = line.strip()
            if not line or not (line.startswith("{") or line.startswith("[")):
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                events.append(payload)
            elif isinstance(payload, list):
                events.extend(item for item in payload if isinstance(item, dict))
        return events


def _extract_tool_name(event: dict[str, Any]) -> str:
    event_type = str(event.get("type", "")).lower()
    if not any(marker in event_type for marker in ("tool", "call")):
        # Some event shapes put tool calls under a nested part object.
        nested_type = str(_find_first_key(event, {"type"}) or "").lower()
        if not any(marker in nested_type for marker in ("tool", "call")):
            return ""
    value = _find_first_key(event, {"tool", "toolName", "tool_name", "name"})
    return str(value) if isinstance(value, str) and value else ""


def _extract_tool_output(event: dict[str, Any]) -> str:
    """Extract inline tool output (OpenCode emits completed tool state in a single event)."""
    part = event.get("part")
    if not isinstance(part, dict):
        return ""
    state = part.get("state")
    if not isinstance(state, dict):
        return ""
    if str(state.get("status", "")).lower() != "completed":
        return ""
    output = state.get("output")
    if isinstance(output, str):
        return output
    if output is not None:
        try:
            return json.dumps(output, ensure_ascii=False)
        except TypeError:
            return str(output)
    metadata = state.get("metadata")
    if isinstance(metadata, dict):
        output = metadata.get("output")
        if isinstance(output, str):
            return output
    return ""


def _extract_tool_id(event: dict[str, Any]) -> str:
    value = _find_first_key(event, {"callID", "toolCallID", "toolCallId", "tool_call_id", "toolUseId", "tool_use_id", "id"})
    return str(value) if isinstance(value, str) else ""


def _extract_tool_result_id(event: dict[str, Any]) -> str:
    event_type = str(event.get("type", "")).lower()
    if "result" not in event_type and "tool" not in event_type:
        return ""
    value = _find_first_key(event, {"toolCallID", "toolCallId", "tool_call_id", "toolUseId", "tool_use_id", "id"})
    return str(value) if isinstance(value, str) else ""


def _looks_like_tool_result(event: dict[str, Any]) -> bool:
    event_type = str(event.get("type", "")).lower()
    return "tool" in event_type and "result" in event_type


def _is_tool_event(event: dict[str, Any]) -> bool:
    event_type = str(event.get("type", "")).lower()
    if "tool" in event_type:
        return True
    part = event.get("part")
    return isinstance(part, dict) and str(part.get("type", "")).lower() == "tool"


def _extract_assistant_text(event: dict[str, Any]) -> str:
    part = event.get("part")
    if isinstance(part, dict) and str(part.get("type", "")).lower() in {"text", "content", "message"}:
        text = part.get("text") or part.get("content")
        if isinstance(text, str):
            return text
    message = event.get("message")
    if isinstance(message, dict) and str(message.get("role", "")).lower() == "assistant":
        return _extract_text(message)
    if str(event.get("role", "")).lower() == "assistant":
        return _extract_text(event)
    return ""


def _find_contract_text(value: Any) -> str:
    if isinstance(value, str):
        return value if '"accepted"' in value or "'accepted'" in value else ""
    if isinstance(value, dict):
        if "accepted" in value:
            try:
                return json.dumps(value, ensure_ascii=False)
            except TypeError:
                return str(value)
        for item in value.values():
            found = _find_contract_text(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_contract_text(item)
            if found:
                return found
    return ""


def _summarize_tool_input(event: dict[str, Any]) -> str:
    value = _find_first_key(event, {"input", "args", "arguments", "parameters"})
    if value is None:
        value = event.get("data", event)
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except TypeError:
        return str(value)


def _extract_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (_extract_text(item) for item in value)))
    if not isinstance(value, dict):
        return ""
    parts: list[str] = []
    for key in ("text", "content", "message", "output", "result"):
        item = value.get(key)
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, (dict, list)):
            nested = _extract_text(item)
            if nested:
                parts.append(nested)
    data = value.get("data")
    if isinstance(data, (dict, list)):
        nested = _extract_text(data)
        if nested:
            parts.append(nested)
    return "\n".join(_dedupe_consecutive(parts))


def _find_first_key(value: Any, keys: set[str]) -> Any:
    if isinstance(value, dict):
        for key in keys:
            if key in value:
                return value[key]
        for item in value.values():
            found = _find_first_key(item, keys)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_first_key(item, keys)
            if found is not None:
                return found
    return None


def _find_usage_dicts(value: Any) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    if isinstance(value, dict):
        usage = value.get("usage")
        if isinstance(usage, dict):
            results.append(usage)
        for item in value.values():
            results.extend(_find_usage_dicts(item))
    elif isinstance(value, list):
        for item in value:
            results.extend(_find_usage_dicts(item))
    return results


def _coerce_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False)
    except TypeError:
        return str(value)


def _dedupe_consecutive(items: list[str]) -> list[str]:
    result: list[str] = []
    for item in items:
        stripped = item.strip()
        if stripped and (not result or result[-1] != stripped):
            result.append(stripped)
    return result


def _dedupe_actions(actions: list[ActionRecord]) -> list[ActionRecord]:
    result: list[ActionRecord] = []
    seen: set[tuple[str, str, str]] = set()
    for action in actions:
        key = (action.tool, action.input, action.output)
        if key in seen:
            continue
        seen.add(key)
        result.append(action)
    return result
