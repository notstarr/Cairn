from __future__ import annotations

import logging
import time

from cairn.dispatcher.config import DispatchConfig, WorkerConfig
from cairn.dispatcher.contracts import parse_json_output, validate_reason_payload
from cairn.dispatcher.prompting import (
    build_rules,
    format_confirmed_vulns,
    format_fact_ids,
    format_open_intents,
    format_pending_vulns,
    load_prompt,
    render_prompt,
)
from cairn.dispatcher.protocol.client import CairnClient
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.containers import ContainerManager
from cairn.dispatcher.runtime.heartbeat import HeartbeatLease
from cairn.dispatcher import hooks
from cairn.dispatcher.tasks.common import (
    LiveActionReporter,
    best_effort_release_reason,
    cancel_reason,
    did_timeout,
    preview,
    report_task_usage,
    run_healthcheck,
    run_worker_process,
    setup_container_agents,
    write_graph_snapshot_reference,
)
from cairn.dispatcher.workers.registry import get_driver
from cairn.server.models import ProjectDetail

LOG = logging.getLogger(__name__)


def _run_reason_model_once(
    *,
    client: CairnClient,
    driver,
    container_manager: ContainerManager,
    container_name: str,
    config: DispatchConfig,
    project: ProjectDetail,
    worker: WorkerConfig,
    lease: HeartbeatLease,
    cancellation: TaskCancellation,
    prompt: str,
    phase: str,
    open_intents_empty_for_validation: bool,
) -> tuple[str | None, str | None, list[dict] | dict | None, list[dict], int, int]:
    """Execute one reason model pass.

    Returns: (error_status, kind, data, vuln_review, execute_ms, total_ms)
    - error_status: one of cancelled/failed/rejected, or None when parsed successfully
    """
    execute_started = time.perf_counter()
    session = driver.prepare_session()
    command = driver.build_execute(worker, prompt, session)
    result = run_worker_process(
        container_manager,
        container_name,
        worker,
        command.argv,
        phase=phase,
        timeout_seconds=config.tasks.reason.timeout,
        lease=lease,
        cancellation=cancellation,
        live_action_reporter=LiveActionReporter(
            client=client,
            driver=driver,
            project_id=project.project.id,
            task_type="reason",
            worker_name=worker.name,
            intent_id=None,
        ),
    )
    execute_ms = int((time.perf_counter() - execute_started) * 1000)
    report_task_usage(client, driver, project.project.id, "reason", worker.name, None, result, execute_ms)
    cancelled = cancel_reason(result, cancellation)
    if cancelled is not None:
        LOG.info(
            "reason cancelled project=%s worker=%s phase=%s reason=%s execute_ms=%s",
            project.project.id,
            worker.name,
            phase,
            cancelled,
            execute_ms,
        )
        return "cancelled", None, None, [], execute_ms, execute_ms
    if lease.failure is not None:
        LOG.warning(
            "heartbeat lost during reason project=%s worker=%s phase=%s status=%s execute_ms=%s",
            project.project.id,
            worker.name,
            phase,
            lease.failure.status_code,
            execute_ms,
        )
        return "failed", None, None, [], execute_ms, execute_ms
    if did_timeout(result):
        LOG.warning(
            "reason timed out project=%s worker=%s phase=%s execute_ms=%s stdout_preview=%s stderr_preview=%s",
            project.project.id,
            worker.name,
            phase,
            execute_ms,
            preview(result.stdout),
            preview(result.stderr),
        )
        return "failed", None, None, [], execute_ms, execute_ms
    if result.returncode != 0:
        LOG.warning(
            "reason command failed project=%s worker=%s phase=%s code=%s execute_ms=%s stdout_preview=%s stderr_preview=%s",
            project.project.id,
            worker.name,
            phase,
            result.returncode,
            execute_ms,
            preview(result.stdout),
            preview(result.stderr),
        )
        return "failed", None, None, [], execute_ms, execute_ms
    try:
        model_output = driver.extract_response_text(result.stdout, result.stderr)
        payload = parse_json_output(model_output)
        kind, data, vuln_review = validate_reason_payload(
            payload,
            open_intents_empty=open_intents_empty_for_validation,
            max_intents=config.tasks.reason.max_intents,
        )
    except Exception as exc:
        LOG.warning(
            "reason parse failed project=%s worker=%s phase=%s error=%s execute_ms=%s stdout_preview=%s stderr_preview=%s",
            project.project.id,
            worker.name,
            phase,
            exc,
            execute_ms,
            preview(result.stdout),
            preview(result.stderr),
        )
        return "failed", None, None, [], execute_ms, execute_ms
    if kind == "rejected":
        LOG.warning(
            "reason rejected project=%s worker=%s phase=%s execute_ms=%s",
            project.project.id,
            worker.name,
            phase,
            execute_ms,
        )
        return "rejected", None, None, vuln_review, execute_ms, execute_ms
    return None, kind, data, vuln_review, execute_ms, execute_ms


def run_reason_task(
    config: DispatchConfig,
    client: CairnClient,
    container_manager: ContainerManager,
    project: ProjectDetail,
    export_yaml: str,
    worker: WorkerConfig,
    cancellation: TaskCancellation,
) -> str:
    driver = get_driver(worker.type)
    task_started = time.perf_counter()
    healthcheck_timeout = config.runtime.healthcheck_timeout
    lease = HeartbeatLease.for_reason(client, project.project.id, worker.name, config.runtime.interval)
    lease.start()
    try:
        container_name = container_manager.ensure_running(project.project.id)
        setup_container_agents(
            container_manager,
            container_name,
            project.project.target_type,
            client=client,
            worker=worker,
            project_id=project.project.id,
        )

        LOG.info(
            "starting container exec project=%s worker=%s phase=reason_healthcheck timeout=%ss",
            project.project.id,
            worker.name,
            healthcheck_timeout,
        )
        healthcheck = run_healthcheck(
            container_manager,
            container_name,
            worker,
            driver.build_healthcheck(worker),
            timeout_seconds=healthcheck_timeout,
            lease=lease,
            cancellation=cancellation,
        )
        cancelled = cancel_reason(healthcheck.result, cancellation)
        if cancelled is not None:
            LOG.info(
                "reason cancelled during healthcheck project=%s worker=%s reason=%s",
                project.project.id,
                worker.name,
                cancelled,
            )
            return "cancelled"
        if lease.failure is not None:
            LOG.warning(
                "heartbeat lost during reason healthcheck project=%s worker=%s status=%s",
                project.project.id,
                worker.name,
                lease.failure.status_code,
            )
            return "failed"
        if healthcheck.result.returncode != 0:
            LOG.warning(
                "worker unhealthy project=%s worker=%s healthcheck_ms=%s stderr=%s",
                project.project.id,
                worker.name,
                healthcheck.duration_ms,
                preview(healthcheck.result.stderr),
            )
            return "unhealthy"
        open_intents = [
            {
                "id": intent.id,
                "from": intent.from_,
                "description": intent.description,
                "worker": intent.worker,
            }
            for intent in project.intents
            if intent.to is None
        ]
        allowed_fact_ids = [fact.id for fact in project.facts if fact.id != "goal"]
        LOG.debug(
            "reason context prepared project=%s worker=%s facts=%s allowed_fact_ids=%s hints=%s open_intents=%s",
            project.project.id,
            worker.name,
            len(project.facts),
            len(allowed_fact_ids),
            len(project.hints),
            len(open_intents),
        )
        pending_vulns = [
            v for v in client.list_vulns(project.project.id)
            if v.get("status") == "open"
        ]
        if pending_vulns:
            # Phase-1: vuln review only (dedicated prompt).
            phase1_prompt = render_prompt(
                load_prompt(config.runtime.prompt_group, "reason_review.md"),
                {
                    "graph_yaml": write_graph_snapshot_reference(
                        container_manager,
                        container_name,
                        export_yaml.strip(),
                        phase="reason_execute_review",
                    ),
                    "pending_vulns": format_pending_vulns(pending_vulns),
                    "rules": build_rules(config.runtime.prompt_group, "reason"),
                },
            )
            error_status, kind_review, _, vuln_review, execute_ms, _ = _run_reason_model_once(
                client=client,
                driver=driver,
                container_manager=container_manager,
                container_name=container_name,
                config=config,
                project=project,
                worker=worker,
                lease=lease,
                cancellation=cancellation,
                prompt=phase1_prompt,
                phase="reason_execute_review",
                # review-only phase should not force intent creation.
                open_intents_empty_for_validation=False,
            )
            if error_status is not None:
                return error_status
            if kind_review != "noop":
                LOG.warning(
                    "reason review phase returned non-noop kind project=%s worker=%s kind=%s",
                    project.project.id,
                    worker.name,
                    kind_review,
                )
                return "failed"
            for review in vuln_review:
                vid = review["id"]
                verdict = review["verdict"]
                review_reason = review.get("reason", "")
                if verdict == "confirm":
                    update_fields: dict[str, str] = {"status": "confirmed", "reviewed_by": worker.name, "review_reason": review_reason}
                    if "severity" in review:
                        update_fields["severity"] = review["severity"]
                    resp = client.update_vuln(project.project.id, vid, **update_fields)
                    if resp.ok:
                        LOG.info("vuln confirmed project=%s vuln=%s severity=%s", project.project.id, vid, review.get("severity", "unchanged"))
                    else:
                        LOG.warning("vuln confirm failed project=%s vuln=%s status=%s", project.project.id, vid, resp.status_code)
                elif verdict == "reject":
                    resp = client.update_vuln(project.project.id, vid, status="invalid", invalid_reason=review_reason, reviewed_by=worker.name, review_reason=review_reason)
                    if resp.ok:
                        LOG.info("vuln rejected project=%s vuln=%s reason=%s", project.project.id, vid, review.get("reason", ""))
                    else:
                        LOG.warning("vuln reject failed project=%s vuln=%s status=%s", project.project.id, vid, resp.status_code)
            confirmed_vulns = [
                v for v in client.list_vulns(project.project.id)
                if v.get("status") == "confirmed" and v.get("severity") != "ignore"
            ]
            # Phase-2: after vuln review, create intents/complete.
            phase2_prompt = render_prompt(
                load_prompt(config.runtime.prompt_group, "reason.md"),
                {
                    "graph_yaml": write_graph_snapshot_reference(
                        container_manager,
                        container_name,
                        export_yaml.strip(),
                        phase="reason_execute_plan",
                    ),
                    "fact_ids": format_fact_ids(allowed_fact_ids),
                    "open_intents": format_open_intents(open_intents),
                    "max_intents": str(config.tasks.reason.max_intents),
                    "rules": "",
                    "confirmed_vulns": format_confirmed_vulns(confirmed_vulns),
                },
            )
            error_status, kind, data, _, execute_ms, _ = _run_reason_model_once(
                client=client,
                driver=driver,
                container_manager=container_manager,
                container_name=container_name,
                config=config,
                project=project,
                worker=worker,
                lease=lease,
                cancellation=cancellation,
                prompt=phase2_prompt,
                phase="reason_execute_plan",
                open_intents_empty_for_validation=not open_intents,
            )
            if error_status is not None:
                return error_status
        else:
            # No pending vulns: single-phase reason pass.
            confirmed_vulns = [
                v for v in client.list_vulns(project.project.id)
                if v.get("status") == "confirmed" and v.get("severity") != "ignore"
            ]
            phase_prompt = render_prompt(
                load_prompt(config.runtime.prompt_group, "reason.md"),
                {
                    "graph_yaml": write_graph_snapshot_reference(
                        container_manager,
                        container_name,
                        export_yaml.strip(),
                        phase="reason_execute",
                    ),
                    "fact_ids": format_fact_ids(allowed_fact_ids),
                    "open_intents": format_open_intents(open_intents),
                    "max_intents": str(config.tasks.reason.max_intents),
                    "rules": "",
                    "confirmed_vulns": format_confirmed_vulns(confirmed_vulns),
                },
            )
            error_status, kind, data, _, execute_ms, _ = _run_reason_model_once(
                client=client,
                driver=driver,
                container_manager=container_manager,
                container_name=container_name,
                config=config,
                project=project,
                worker=worker,
                lease=lease,
                cancellation=cancellation,
                prompt=phase_prompt,
                phase="reason_execute",
                open_intents_empty_for_validation=not open_intents,
            )
            if error_status is not None:
                return error_status

        total_ms = int((time.perf_counter() - task_started) * 1000)
        if kind == "complete":
            response = client.complete(project.project.id, data["from"], data["description"], worker.name)
            if response.status_code == 403:
                LOG.info("project became inactive during reason complete project=%s worker=%s", project.project.id, worker.name)
                return "success"
            if not response.ok:
                LOG.warning(
                    "reason complete write failed project=%s worker=%s status=%s body=%s",
                    project.project.id,
                    worker.name,
                    response.status_code,
                    response.text,
                )
                return "failed"
            LOG.info(
                "project completed project=%s worker=%s from=%s execute_ms=%s total_ms=%s",
                project.project.id,
                worker.name,
                data["from"],
                execute_ms,
                total_ms,
            )
            hooks.emit(
                "after_project_complete",
                client=client,
                project=project,
                description=data["description"],
                worker=worker,
                config=config,
            )
            return "success"
        if kind == "intents":
            created = 0
            for intent_data in data:
                response = client.create_intent(project.project.id, intent_data["from"], intent_data["description"], worker.name)
                if response.status_code == 403:
                    LOG.info("project became inactive during reason intent create project=%s worker=%s created=%s", project.project.id, worker.name, created)
                    return "success"
                if response.status_code == 409:
                    LOG.info("reason intent lost race project=%s worker=%s from=%s", project.project.id, worker.name, intent_data["from"])
                    continue
                if not response.ok:
                    LOG.warning(
                        "reason intent write failed project=%s worker=%s status=%s body=%s",
                        project.project.id,
                        worker.name,
                        response.status_code,
                        response.text,
                    )
                    continue
                created += 1
                LOG.info(
                    "reason created intent project=%s worker=%s from=%s description=%s",
                    project.project.id,
                    worker.name,
                    intent_data["from"],
                    intent_data["description"],
                )
            LOG.info(
                "reason finished project=%s worker=%s created_intents=%s/%s execute_ms=%s total_ms=%s",
                project.project.id,
                worker.name,
                created,
                len(data),
                execute_ms,
                total_ms,
            )
            if created == 0:
                LOG.warning(
                    "reason created no intents project=%s worker=%s attempted=%s execute_ms=%s total_ms=%s",
                    project.project.id,
                    worker.name,
                    len(data),
                    execute_ms,
                    total_ms,
                )
                return "failed"
            return "success"
        LOG.info(
            "reason finished without graph change project=%s worker=%s execute_ms=%s total_ms=%s",
            project.project.id,
            worker.name,
            execute_ms,
            total_ms,
        )
        return "success"
    finally:
        lease.stop()
        best_effort_release_reason(client, project.project.id, worker.name)
