from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from dataclasses import field
import hashlib

import json

from cairn.dispatcher.config import DispatchConfig, WorkerConfig
from cairn.dispatcher import hooks
from cairn.dispatcher.protocol.client import CairnClient
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.containers import ContainerManager
from cairn.dispatcher.runtime.heartbeat import HeartbeatLease
from cairn.dispatcher.runtime.process import ProcessResult
from cairn.dispatcher.workers.base import WorkerDriver

HEALTHCHECK_COMMUNICATE_GRACE_SECONDS = 10
PROCESS_COMMUNICATE_GRACE_SECONDS = 15
LOG_PREVIEW_LIMIT = 1200
GRAPH_SNAPSHOT_ROOT = "/tmp/cairn-prompts"
AGENTS_MD_PATH = "/home/kali/workspace/AGENTS.md"
MCP_CONFIG_PATH = "/home/kali/workspace/.mcp.json"
MEMORY_MD_PATH = "/home/kali/workspace/memory.md"
_CLAUDE_PROJECTS_DIR = "/home/kali/.claude/projects"
_EMPTY_MCP_CONFIG = json.dumps({"mcpServers": {}})
_agents_configured: set[str] = set()
LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class HealthcheckRun:
    result: ProcessResult
    duration_ms: int


@dataclass(slots=True)
class ConcludeWriteResult:
    status: str
    fact_id: str | None = None


@dataclass(slots=True)
class LiveActionReporter:
    client: CairnClient
    driver: WorkerDriver
    project_id: str
    task_type: str
    worker_name: str
    intent_id: str | None
    flush_interval_seconds: float = 2.5
    seen_action_keys: set[str] = field(default_factory=set)
    reported_action_fingerprints: dict[str, str] = field(default_factory=dict)


def report_vulns_from_output(
    client: CairnClient,
    project_id: str,
    worker_name: str,
    vulns: list[dict[str, str]],
) -> int:
    """Report vulns extracted from worker JSON output. Returns count reported."""
    if not vulns:
        return 0
    existing = {v.get("title", "").strip().lower() for v in client.list_vulns(project_id)}
    count = 0
    for v in vulns:
        title = v.get("title", "").strip()
        if not title or title.lower() in existing:
            continue
        severity = v.get("severity", "low")
        desc = v.get("description", "")
        evidence = v.get("evidence", "") or desc
        result = client.create_vuln(
            project_id,
            title=title,
            severity=severity,
            description=desc,
            reported_by=worker_name,
            evidence=evidence,
        )
        if result.ok:
            existing.add(title.lower())
            count += 1
            LOG.info("vuln reported project=%s worker=%s title=%r severity=%s", project_id, worker_name, title, severity)
        else:
            LOG.warning("vuln report failed project=%s title=%r status=%s", project_id, title, result.status_code)
    return count


def preview(text: str, limit: int = LOG_PREVIEW_LIMIT) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[:limit] + "..."


def did_timeout(result: ProcessResult) -> bool:
    return not result.cancelled and (result.timed_out or result.returncode in (124, 137))


def cancel_reason(result: ProcessResult, cancellation: TaskCancellation | None = None) -> str | None:
    if result.cancelled:
        return result.cancel_reason or "cancelled"
    if cancellation is not None:
        return cancellation.reason
    return None


def communicate_timeout(timeout_seconds: int, grace_seconds: int = PROCESS_COMMUNICATE_GRACE_SECONDS) -> int:
    return timeout_seconds + grace_seconds


def setup_container_agents(
    container_manager: ContainerManager,
    container_name: str,
    target_type: str,
    *,
    client: CairnClient | None = None,
    worker: WorkerConfig | None = None,
    project_id: str | None = None,
) -> None:
    """Prepare container agent files.

    Always writes an empty .mcp.json by default. Plugins may listen on the
    ``before_task_execute`` hook to override AGENTS.md / .mcp.json for their
    own worker types (e.g. miniapp).
    """
    key = f"{container_name}:{target_type}:{worker.type if worker else ''}"
    if key in _agents_configured:
        if _is_opencode_like(worker):
            _prepare_opencode_workspace(container_manager, container_name)
            if client and project_id:
                _sync_opencode_memory_context(container_manager, container_name, client, project_id)
        return
    container_manager.write_text_file(container_name, MCP_CONFIG_PATH, _EMPTY_MCP_CONFIG)
    # Clear Claude Code cross-project memory contamination
    if worker and worker.type == "claudecode":
        try:
            container_manager.exec_run(container_name, ["rm", "-rf", _CLAUDE_PROJECTS_DIR])
        except Exception:
            LOG.debug("failed to clear claude projects dir in %s", container_name, exc_info=True)
    # Clear opencode-ai cross-session contamination
    if worker and worker.type == "opencode_ai":
        _ensure_opencode_ai_cli(container_manager, container_name)
        try:
            container_manager.exec_run(container_name, ["rm", "-rf", "/tmp/cairn-opencode-ai"])
            container_manager.exec_run(container_name, ["rm", "-rf", "/home/kali/.local/share/opencode"])
        except Exception:
            LOG.debug("failed to clear opencode-ai data dir in %s", container_name, exc_info=True)
    hooks.emit(
        "before_task_execute",
        container_manager=container_manager,
        container_name=container_name,
        target_type=target_type,
        worker=worker,
        project_id=project_id,
    )
    if _is_opencode_like(worker):
        _prepare_opencode_workspace(container_manager, container_name)
        if client and project_id:
            _sync_opencode_memory_context(container_manager, container_name, client, project_id)
    _agents_configured.add(key)


def _is_opencode_like(worker: WorkerConfig | None) -> bool:
    return bool(worker and worker.type == "opencode_ai")


def _ensure_opencode_ai_cli(container_manager: ContainerManager, container_name: str) -> None:
    try:
        container_manager.exec_run(
            container_name,
            ["sh", "-lc", "command -v opencode >/dev/null 2>&1 || sudo npm install -g opencode-ai@1.16.0"],
        )
    except Exception:
        LOG.warning("failed to ensure opencode-ai cli in %s", container_name, exc_info=True)


def _prepare_opencode_workspace(container_manager: ContainerManager, container_name: str) -> None:
    try:
        container_manager.exec_run(
            container_name,
            ["rm", "-rf", AGENTS_MD_PATH, "/home/kali/workspace/CLAUDE.md", "/home/kali/workspace/.agents", "/home/kali/workspace/.claude"],
        )
    except Exception:
        LOG.debug("failed to remove AGENTS.md for opencode in %s", container_name, exc_info=True)


def _sync_opencode_memory_context(
    container_manager: ContainerManager,
    container_name: str,
    client: CairnClient,
    project_id: str,
) -> None:
    memories: list[dict] = []
    try:
        memories = client.list_project_memories(project_id)
    except Exception:
        LOG.debug("failed to list project memories project=%s", project_id, exc_info=True)
    content = _render_memory_markdown(memories)
    container_manager.write_text_file(container_name, MEMORY_MD_PATH, content)
    LOG.info(
        "opencode memory context prepared project=%s memories=%s path=%s",
        project_id,
        len(memories),
        MEMORY_MD_PATH,
    )


def _render_memory_markdown(memories: list[dict], *, max_items: int = 50, max_chars: int = 20000) -> str:
    lines = [
        "# Cairn Memories",
        "",
        "这些内容由 Cairn 注入，供任务执行前参考。",
        "请结合当前目标判断是否采用，不要机械套用。",
        "",
    ]
    seen: set[str] = set()
    count = 0
    for mem in memories:
        raw_content = str(mem.get("content", "")).strip()
        if not raw_content:
            continue
        normalized = " ".join(raw_content.split()).lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        source = str(mem.get("source", "unknown")).strip() or "unknown"
        scope = str(mem.get("scope", "unknown")).strip() or "unknown"
        lines.append(f"- [{scope}] {raw_content} (source: {source})")
        count += 1
        if count >= max_items:
            break
    if count == 0:
        lines.append("- 暂无可用记忆。")
    text = "\n".join(lines).strip() + "\n"
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "\n"


def write_graph_snapshot_reference(
    container_manager: ContainerManager,
    container_name: str,
    graph_yaml: str,
    *,
    phase: str,
) -> str:
    path = f"{GRAPH_SNAPSHOT_ROOT}/{phase}-{uuid.uuid4().hex[:12]}/graph.yaml"
    container_manager.write_text_file(container_name, path, graph_yaml)
    return (
        "The graph YAML snapshot is stored in this file inside the current container:\n\n"
        f"{path}\n\n"
        "Before using the graph, read the entire file and treat its contents as the YAML snapshot "
        "for this Graph section."
    )


def run_healthcheck(
    container_manager: ContainerManager,
    container_name: str,
    worker: WorkerConfig,
    command: list[str],
    *,
    timeout_seconds: int,
    lease: HeartbeatLease | None = None,
    cancellation: TaskCancellation | None = None,
) -> HealthcheckRun:
    process = container_manager.build_exec_process(
        container_name,
        dict(worker.env),
        command,
        timeout_seconds=timeout_seconds,
    )
    process.start()
    if lease is not None:
        lease.attach_process(process)
    if cancellation is not None:
        cancellation.attach_process(process)
    started = time.perf_counter()
    try:
        result = process.communicate(timeout=communicate_timeout(timeout_seconds, HEALTHCHECK_COMMUNICATE_GRACE_SECONDS))
    finally:
        if lease is not None:
            lease.attach_process(None)
        if cancellation is not None:
            cancellation.attach_process(None)
    duration_ms = int((time.perf_counter() - started) * 1000)
    return HealthcheckRun(result=result, duration_ms=duration_ms)


def run_worker_process(
    container_manager: ContainerManager,
    container_name: str,
    worker: WorkerConfig,
    argv: list[str],
    *,
    phase: str,
    timeout_seconds: int,
    lease: HeartbeatLease | None = None,
    cancellation: TaskCancellation | None = None,
    live_action_reporter: LiveActionReporter | None = None,
) -> ProcessResult:
    LOG.info(
        "starting container exec container=%s worker=%s phase=%s timeout=%ss",
        container_name,
        worker.name,
        phase,
        timeout_seconds,
    )
    process = container_manager.build_exec_process(
        container_name,
        dict(worker.env),
        argv,
        timeout_seconds=timeout_seconds,
    )
    process.start()
    if lease is not None:
        lease.attach_process(process)
    if cancellation is not None:
        cancellation.attach_process(process)
    try:
        if live_action_reporter is None:
            return process.communicate(timeout=communicate_timeout(timeout_seconds))

        LOG.info(
            "live action reporting enabled project=%s worker=%s task=%s",
            live_action_reporter.project_id,
            live_action_reporter.worker_name,
            live_action_reporter.task_type,
        )
        stdout_offset = 0
        stderr_offset = 0
        total_stdout_bytes = 0
        total_stderr_bytes = 0
        loop_count = 0
        while True:
            loop_count += 1
            finished = process.wait(timeout=live_action_reporter.flush_interval_seconds)
            out_delta, err_delta, stdout_offset, stderr_offset = process.read_since(stdout_offset, stderr_offset)
            total_stdout_bytes += len(out_delta)
            total_stderr_bytes += len(err_delta)
            if loop_count % 8 == 0:
                LOG.info(
                    "live action poll project=%s worker=%s loops=%s stdout_bytes=%s stderr_bytes=%s",
                    live_action_reporter.project_id,
                    live_action_reporter.worker_name,
                    loop_count,
                    total_stdout_bytes,
                    total_stderr_bytes,
                )
            if out_delta or err_delta:
                _report_live_actions(live_action_reporter, out_delta, err_delta)
            if finished:
                break
        out_delta, err_delta, stdout_offset, stderr_offset = process.read_since(stdout_offset, stderr_offset)
        if out_delta or err_delta:
            _report_live_actions(live_action_reporter, out_delta, err_delta)
        return process.communicate(timeout=0)
    finally:
        if lease is not None:
            lease.attach_process(None)
        if cancellation is not None:
            cancellation.attach_process(None)


def project_allows_conclude_fallback(client: CairnClient, project_id: str, *, worker_name: str, intent_id: str) -> bool:
    project = client.get_project(project_id)
    if project.project.status == "active":
        return True
    LOG.info(
        "skip conclude fallback because project is no longer active project=%s intent=%s worker=%s status=%s",
        project_id,
        intent_id,
        worker_name,
        project.project.status,
    )
    return False


def best_effort_release_reason(client: CairnClient, project_id: str, worker_name: str) -> None:
    response = client.release_reason(project_id, worker_name)
    if not response.ok and response.status_code not in (403, 409):
        LOG.warning(
            "reason release failed project=%s worker=%s status=%s",
            project_id,
            worker_name,
            response.status_code,
        )
    elif response.ok:
        LOG.info("released reason project=%s worker=%s", project_id, worker_name)
    else:
        LOG.info(
            "reason release skipped project=%s worker=%s status=%s",
            project_id,
            worker_name,
            response.status_code,
        )


def write_conclude_result(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    description: str,
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
    config: DispatchConfig | None = None,
    vulns: list[dict[str, str]] | None = None,
) -> str:
    return write_conclude_result_with_fact_id(
        client,
        project_id,
        intent_id,
        worker_name,
        description,
        source=source,
        phase_ms=phase_ms,
        total_ms=total_ms,
        config=config,
        vulns=vulns,
    ).status


def write_conclude_result_with_fact_id(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    description: str,
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
    config: DispatchConfig | None = None,
    vulns: list[dict[str, str]] | None = None,
) -> ConcludeWriteResult:
    response = client.conclude(project_id, intent_id, worker_name, description)
    if response.ok:
        fact_id: str | None = None
        if isinstance(response.data, dict):
            fact = response.data.get("fact")
            if isinstance(fact, dict):
                candidate = fact.get("id")
                if isinstance(candidate, str) and candidate:
                    fact_id = candidate
        if total_ms is None:
            LOG.info(
                "intent concluded project=%s intent=%s worker=%s source=%s phase_ms=%s",
                project_id,
                intent_id,
                worker_name,
                source,
                phase_ms,
            )
        else:
            LOG.info(
                "intent concluded project=%s intent=%s worker=%s source=%s phase_ms=%s total_ms=%s",
                project_id,
                intent_id,
                worker_name,
                source,
                phase_ms,
                total_ms,
            )
        if vulns:
            report_vulns_from_output(client, project_id, worker_name, vulns)
        return ConcludeWriteResult(status="success", fact_id=fact_id)
    if response.status_code == 403:
        LOG.info(
            "project became inactive during conclude project=%s intent=%s worker=%s",
            project_id,
            intent_id,
            worker_name,
        )
    else:
        LOG.warning(
            "conclude write failed project=%s intent=%s worker=%s status=%s body=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
            response.text,
        )
    best_effort_release(client, project_id, intent_id, worker_name)
    return ConcludeWriteResult(status="failed", fact_id=None)


def best_effort_release(client: CairnClient, project_id: str, intent_id: str, worker_name: str) -> None:
    response = client.release(project_id, intent_id, worker_name)
    if not response.ok and response.status_code not in (403, 409):
        LOG.warning(
            "release failed project=%s intent=%s worker=%s status=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
        )
    elif response.ok:
        LOG.info("released intent project=%s intent=%s worker=%s", project_id, intent_id, worker_name)
    else:
        LOG.info(
            "release skipped project=%s intent=%s worker=%s status=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
        )


def _build_action_dicts(
    actions: list[object],
    *,
    task_type: str,
    worker_name: str,
    intent_id: str | None,
) -> list[dict[str, object | None]]:
    output: list[dict[str, object | None]] = []
    for idx, action in enumerate(actions):
        tool = str(getattr(action, "tool", "") or "").strip()
        tool_input = str(getattr(action, "input", "") or "")
        tool_output = str(getattr(action, "output", "") or "")
        exit_code = getattr(action, "exit_code", None)
        tool_id = str(getattr(action, "_tool_id", "") or "").strip()
        action_identity = f"tool_id:{tool_id}" if tool_id else f"fallback:{idx}:{tool}:{tool_input}"
        action_key = hashlib.sha1(
            f"{task_type}|{worker_name}|{intent_id or ''}|{action_identity}".encode("utf-8")
        ).hexdigest()
        output.append(
            {
                "tool": tool,
                "input": tool_input,
                "output": tool_output,
                "exit_code": exit_code,
                "action_key": action_key,
            }
        )
    return output


def _report_live_actions(reporter: LiveActionReporter, stdout: str, stderr: str) -> None:
    try:
        actions = reporter.driver.extract_actions(stdout, stderr)
        if not actions:
            return
        LOG.info(
            "live actions extracted project=%s worker=%s parsed=%s",
            reporter.project_id,
            reporter.worker_name,
            len(actions),
        )
        payload = _build_action_dicts(
            actions,
            task_type=reporter.task_type,
            worker_name=reporter.worker_name,
            intent_id=reporter.intent_id,
        )
        incremental: list[dict[str, object | None]] = []
        incremental_fingerprints: dict[str, str] = {}
        for item in payload:
            action_key = str(item["action_key"])
            fingerprint = hashlib.sha1(
                json.dumps(
                    {
                        "tool": item.get("tool"),
                        "input": item.get("input"),
                        "output": item.get("output"),
                        "exit_code": item.get("exit_code"),
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            if reporter.reported_action_fingerprints.get(action_key) == fingerprint:
                continue
            incremental.append(item)
            incremental_fingerprints[action_key] = fingerprint
        if not incremental:
            return
        response = reporter.client.report_actions(
            project_id=reporter.project_id,
            worker=reporter.worker_name,
            intent_id=reporter.intent_id,
            actions=incremental,
        )
        if response.ok:
            for item in incremental:
                action_key = str(item["action_key"])
                reporter.seen_action_keys.add(action_key)
                reporter.reported_action_fingerprints[action_key] = incremental_fingerprints[action_key]
            LOG.info(
                "live actions reported project=%s worker=%s count=%s total_seen=%s",
                reporter.project_id,
                reporter.worker_name,
                len(incremental),
                len(reporter.seen_action_keys),
            )
        else:
            LOG.warning(
                "live actions report failed project=%s worker=%s status=%s",
                reporter.project_id,
                reporter.worker_name,
                response.status_code,
            )
    except Exception as exc:
        LOG.warning(
            "live actions report error project=%s worker=%s error=%s",
            reporter.project_id,
            reporter.worker_name,
            exc,
            exc_info=True,
        )


def report_task_usage(
    client: CairnClient,
    driver: WorkerDriver,
    project_id: str,
    task_type: str,
    worker_name: str,
    intent_id: str | None,
    result: ProcessResult,
    duration_ms: int,
) -> None:
    """Best-effort token usage reporting. Never raises."""
    try:
        input_tokens, output_tokens = driver.extract_usage(result.stdout, result.stderr)
        if input_tokens or output_tokens:
            response = client.report_usage(
                project_id=project_id,
                task_type=task_type,
                worker=worker_name,
                intent_id=intent_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                duration_ms=duration_ms,
            )
            if response.ok:
                LOG.info(
                    "usage reported project=%s task=%s worker=%s input=%s output=%s",
                    project_id,
                    task_type,
                    worker_name,
                    input_tokens,
                    output_tokens,
                )
            else:
                LOG.debug(
                    "usage report failed project=%s task=%s worker=%s status=%s",
                    project_id,
                    task_type,
                    worker_name,
                    response.status_code,
                )
    except Exception:
        LOG.debug("usage report error project=%s worker=%s", project_id, worker_name, exc_info=True)
