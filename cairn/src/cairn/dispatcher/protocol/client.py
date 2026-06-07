from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import logging
import threading

from pydantic import TypeAdapter
import requests
from requests.adapters import HTTPAdapter

from cairn.server.models import Intent, ProjectDetail, ProjectSummary, Settings

LOG = logging.getLogger(__name__)


class ProtocolError(RuntimeError):
    def __init__(self, message: str, status_code: int, response_text: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.response_text = response_text


@dataclass(slots=True)
class ApiResult:
    status_code: int
    data: Any | None = None
    text: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300


class CairnClient:
    def __init__(self, base_url: str, timeout: float = 10.0):
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._summary_adapter = TypeAdapter(list[ProjectSummary])
        self._local = threading.local()
        self._sessions: dict[int, requests.Session] = {}
        self._sessions_lock = threading.Lock()

    def close(self) -> None:
        with self._sessions_lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close()

    def list_projects(self) -> list[ProjectSummary]:
        response = self._session().get(self._url("/projects"), timeout=self._timeout)
        response.raise_for_status()
        return self._summary_adapter.validate_python(response.json())

    def get_project(self, project_id: str) -> ProjectDetail:
        response = self._session().get(self._url(f"/projects/{project_id}"), timeout=self._timeout)
        response.raise_for_status()
        return ProjectDetail.model_validate(response.json())

    def get_settings(self) -> Settings:
        response = self._session().get(self._url("/settings"), timeout=self._timeout)
        response.raise_for_status()
        return Settings.model_validate(response.json())

    def export_project(self, project_id: str) -> str:
        response = self._session().get(
            self._url(f"/projects/{project_id}/export"),
            params={"format": "yaml"},
            timeout=self._timeout,
        )
        response.raise_for_status()
        return response.text

    def register_workers(self, workers: list[dict]) -> ApiResult:
        return self._request_json("PUT", "/dispatch-workers", json={"workers": workers})

    def fetch_token_workers(self) -> list[dict]:
        response = self._session().get(self._url("/api-tokens/worker-configs"), timeout=self._timeout)
        response.raise_for_status()
        return response.json()

    def heartbeat(self, project_id: str, intent_id: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/intents/{intent_id}/heartbeat",
            json={"worker": worker},
        )

    def claim_reason(self, project_id: str, worker: str, trigger: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/reason/claim",
            json={"worker": worker, "trigger": trigger},
        )

    def reason_heartbeat(self, project_id: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/reason/heartbeat",
            json={"worker": worker},
        )

    def release_reason(self, project_id: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/reason/release",
            json={"worker": worker},
        )

    def release(self, project_id: str, intent_id: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/intents/{intent_id}/release",
            json={"worker": worker},
        )

    def conclude(self, project_id: str, intent_id: str, worker: str, description: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/intents/{intent_id}/conclude",
            json={"worker": worker, "description": description},
        )

    def complete(self, project_id: str, from_ids: list[str], description: str, worker: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/complete",
            json={"from": from_ids, "description": description, "worker": worker},
        )

    def list_vulns(self, project_id: str) -> list[dict]:
        result = self._request_json("GET", f"/projects/{project_id}/vulns", json={})
        if result.ok and isinstance(result.data, list):
            return result.data
        return []

    def create_vuln(self, project_id: str, title: str, severity: str, description: str, reported_by: str, evidence: str = "") -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/vulns",
            json={"title": title, "severity": severity, "description": description, "evidence": evidence, "reported_by": reported_by},
        )

    def update_vuln(self, project_id: str, vuln_id: str, **fields: str) -> ApiResult:
        return self._request_json(
            "PATCH",
            f"/projects/{project_id}/vulns/{vuln_id}",
            json=fields,
        )

    def list_project_memories(self, project_id: str) -> list[dict]:
        result = self._request_json("GET", f"/projects/{project_id}/memories")
        return result.data if result.data else []

    def list_memories(self, scope: str | None = None) -> list[dict]:
        path = "/memories"
        if scope:
            path += f"?scope={scope}"
        result = self._request_json("GET", path)
        return result.data if result.data else []

    def create_memory(self, scope: str, content: str, source: str, project_id: str | None = None) -> ApiResult:
        body: dict[str, Any] = {"scope": scope, "content": content, "source": source}
        if project_id:
            body["project_id"] = project_id
        return self._request_json("POST", "/memories", json=body)

    def report_usage(
        self,
        project_id: str,
        task_type: str,
        worker: str,
        intent_id: str | None,
        input_tokens: int,
        output_tokens: int,
        duration_ms: int,
    ) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/usage",
            json={
                "task_type": task_type,
                "worker": worker,
                "intent_id": intent_id,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "duration_ms": duration_ms,
            },
        )

    def report_actions(
        self,
        project_id: str,
        worker: str,
        intent_id: str | None,
        actions: list[dict],
    ) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/actions",
            json={
                "worker": worker,
                "intent_id": intent_id,
                "actions": actions,
            },
        )

    def report_task_run(
        self,
        project_id: str,
        task_type: str,
        worker: str,
        worker_type: str,
        outcome: str,
        duration_ms: int,
        intent_id: str | None = None,
    ) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/task-runs",
            json={
                "task_type": task_type,
                "worker": worker,
                "worker_type": worker_type,
                "intent_id": intent_id,
                "outcome": outcome,
                "duration_ms": duration_ms,
            },
        )

    def create_intent(self, project_id: str, from_ids: list[str], description: str, creator: str) -> ApiResult:
        return self._request_json(
            "POST",
            f"/projects/{project_id}/intents",
            json={"from": from_ids, "description": description, "creator": creator, "worker": None},
        )

    def _request_json(self, method: str, path: str, json: dict[str, Any] | None = None) -> ApiResult:
        try:
            response = self._session().request(
                method,
                self._url(path),
                json=json,
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            LOG.warning("request failed method=%s path=%s error=%s", method, path, exc)
            return ApiResult(status_code=0, text=str(exc))
        data: Any | None = None
        if response.headers.get("content-type", "").startswith("application/json"):
            data = response.json()
        return ApiResult(status_code=response.status_code, data=data, text=response.text)

    def _url(self, path: str) -> str:
        return f"{self._base_url}{path}"

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is not None:
            return session

        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=64, pool_maxsize=64, pool_block=False)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        self._local.session = session
        with self._sessions_lock:
            self._sessions[threading.get_ident()] = session
        return session
