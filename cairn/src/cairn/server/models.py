from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class Settings(BaseModel):
    intent_timeout: int = Field(ge=5)
    reason_timeout: int = Field(ge=5)


class Vuln(BaseModel):
    id: str
    project_id: str
    title: str
    severity: str
    description: str
    evidence: str
    status: str
    invalid_reason: str = ""
    reported_by: str
    reviewed_by: str = ""
    review_reason: str = ""
    created_at: str
    updated_at: str


class CreateVulnRequest(BaseModel):
    title: str
    severity: str = "medium"
    description: str
    evidence: str
    reported_by: str = ""
    reviewed_by: str = ""
    review_reason: str = ""

    @classmethod
    def __get_validators__(cls):
        yield cls.validate


class UpdateVulnRequest(BaseModel):
    title: str | None = None
    severity: str | None = None
    description: str | None = None
    evidence: str | None = None
    status: str | None = None
    invalid_reason: str | None = None
    reviewed_by: str | None = None
    review_reason: str | None = None


class Fact(BaseModel):
    id: str
    description: str


class Intent(BaseModel):
    id: str
    from_: list[str] = Field(alias="from")
    to: str | None = None
    description: str
    creator: str
    worker: str | None = None
    last_heartbeat_at: str | None = None
    created_at: str
    concluded_at: str | None = None

    model_config = {"populate_by_name": True}


class Hint(BaseModel):
    id: str
    content: str
    creator: str
    created_at: str


class ProjectReason(BaseModel):
    worker: str
    trigger: str
    started_at: str
    last_heartbeat_at: str


class ProjectMeta(BaseModel):
    id: str
    title: str
    target_type: str = "web"
    status: Literal["active", "stopped", "completed"]
    created_at: str
    reason: ProjectReason | None = None
    preferred_worker: str | None = None


class ProjectSummary(ProjectMeta):
    fact_count: int
    intent_count: int
    working_intent_count: int
    unclaimed_intent_count: int
    hint_count: int


class ProjectDetail(BaseModel):
    project: ProjectMeta
    facts: list[Fact]
    intents: list[Intent]
    hints: list[Hint]


class CreateHintInline(BaseModel):
    content: str
    creator: str

    @field_validator("content", "creator")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class CreateProjectRequest(BaseModel):
    title: str
    target_type: str = "web"
    origin: str
    goal: str
    hints: list[CreateHintInline] | None = None
    preferred_worker: str | None = None
    memory_ids: list[int] | None = None

    @field_validator("title", "origin", "goal")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class CreateHintRequest(BaseModel):
    content: str
    creator: str

    @field_validator("content", "creator")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class CreateIntentRequest(BaseModel):
    from_: list[str] = Field(alias="from", min_length=1)
    description: str
    creator: str
    worker: str | None = None

    model_config = {"populate_by_name": True}

    @field_validator("description", "creator", "worker")
    @classmethod
    def validate_non_empty_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("from_")
    @classmethod
    def validate_fact_ids(cls, value: list[str]) -> list[str]:
        cleaned = []
        for item in value:
            text = item.strip()
            if not text:
                raise ValueError("fact ids must not be empty")
            cleaned.append(text)
        return cleaned


class HeartbeatRequest(BaseModel):
    worker: str

    @field_validator("worker")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class ReasonClaimRequest(BaseModel):
    worker: str
    trigger: str

    @field_validator("worker", "trigger")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class ConcludeRequest(BaseModel):
    worker: str
    description: str

    @field_validator("worker", "description")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class CompleteRequest(BaseModel):
    from_: list[str] = Field(alias="from", min_length=1)
    description: str
    worker: str

    model_config = {"populate_by_name": True}

    @field_validator("description", "worker")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("from_")
    @classmethod
    def validate_fact_ids(cls, value: list[str]) -> list[str]:
        cleaned = []
        for item in value:
            text = item.strip()
            if not text:
                raise ValueError("fact ids must not be empty")
            cleaned.append(text)
        return cleaned


class ConcludeResponse(BaseModel):
    fact: Fact
    intent: Intent


class ReportUsageRequest(BaseModel):
    task_type: str
    worker: str
    intent_id: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0


class WorkerUsage(BaseModel):
    worker: str
    input_tokens: int
    output_tokens: int
    duration_ms: int
    task_count: int


class ProjectUsageSummary(BaseModel):
    project_id: str
    total_input_tokens: int
    total_output_tokens: int
    total_tokens: int
    total_duration_ms: int
    task_count: int
    by_worker: list[WorkerUsage]


class ReportTaskRunRequest(BaseModel):
    task_type: str
    worker: str
    worker_type: str = ""
    intent_id: str | None = None
    outcome: str
    duration_ms: int = 0


class TaskRunRow(BaseModel):
    id: int
    project_id: str
    task_type: str
    worker: str
    worker_type: str
    intent_id: str | None
    outcome: str
    duration_ms: int
    created_at: str


class TaskRunStats(BaseModel):
    total: int
    by_outcome: dict[str, int]
    by_worker: dict[str, int]
    by_task_type: dict[str, int]


class WorkerRunSummary(BaseModel):
    worker: str
    worker_type: str
    total: int
    success: int
    timeout: int
    rejected: int
    failed: int
    success_rate: float
    timeout_rate: float
    rejected_rate: float


class UpdateProjectStatusRequest(BaseModel):
    status: Literal["active", "stopped"]


class UpdateProjectTitleRequest(BaseModel):
    title: str

    @field_validator("title")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class ActionItem(BaseModel):
    tool: str
    input: str = ""
    output: str = ""
    exit_code: int | None = None
    action_key: str | None = None


class ReportActionsRequest(BaseModel):
    worker: str
    intent_id: str | None = None
    actions: list[ActionItem] = []


class ActionRow(BaseModel):
    id: int
    project_id: str
    intent_id: str | None
    worker: str
    tool: str
    input: str
    output: str
    exit_code: int | None
    created_at: str


class ActionStats(BaseModel):
    total: int
    by_tool: dict[str, int]
    by_worker: dict[str, int]


class Memory(BaseModel):
    id: int
    scope: str
    project_id: str | None = None
    content: str
    enabled: bool
    source: str
    created_at: str


class CreateMemoryRequest(BaseModel):
    scope: str = "global"
    project_id: str | None = None
    content: str
    source: str = "human"

    @field_validator("content")
    @classmethod
    def validate_non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be empty")
        return value.strip()

    @field_validator("scope")
    @classmethod
    def validate_scope(cls, value: str) -> str:
        if value not in ("global", "project"):
            raise ValueError("scope must be 'global' or 'project'")
        return value


class UpdateMemoryRequest(BaseModel):
    content: str | None = None
    enabled: bool | None = None


class NodeFeedbackMemoryRequest(BaseModel):
    node_type: Literal["fact", "intent"]
    node_id: str
    reason: str
    feedback_type: str = "general"

    @field_validator("node_id", "reason")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("feedback_type")
    @classmethod
    def validate_feedback_type(cls, value: str) -> str:
        text = value.strip().lower()
        allowed = {"general", "dead_end", "false_positive", "high_value_path", "needs_deeper_test"}
        if text not in allowed:
            raise ValueError(f"feedback_type must be one of: {', '.join(sorted(allowed))}")
        return text


class UpdateProjectWorkerRequest(BaseModel):
    preferred_worker: str | None = None


class ReopenRequest(BaseModel):
    description: str
    creator: str

    @field_validator("description", "creator")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class ReopenResponse(BaseModel):
    project: ProjectMeta
    fact: Fact
    intent: Intent
