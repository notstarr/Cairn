from __future__ import annotations

from pydantic import BaseModel, Field, field_validator
from fastapi import APIRouter

from cairn.server.db import get_conn
from cairn.server.services import utcnow

router = APIRouter(tags=["workers"])


class DispatchWorkerItem(BaseModel):
    name: str
    worker_type: str = ""

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class RegisterDispatchWorkersRequest(BaseModel):
    workers: list[DispatchWorkerItem] = Field(default_factory=list)


@router.get("/api-tokens/worker-configs")
def get_token_worker_configs():
    return []


@router.put("/dispatch-workers")
def register_dispatch_workers(body: RegisterDispatchWorkersRequest):
    now = utcnow()
    with get_conn() as conn:
        names = [worker.name for worker in body.workers]
        if names:
            placeholders = ",".join("?" for _ in names)
            conn.execute(f"DELETE FROM dispatcher_workers WHERE name NOT IN ({placeholders})", names)
        else:
            conn.execute("DELETE FROM dispatcher_workers")
        conn.executemany(
            """
            INSERT INTO dispatcher_workers (name, worker_type, registered_at)
            VALUES (?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                worker_type = excluded.worker_type,
                registered_at = excluded.registered_at
            """,
            [(worker.name, worker.worker_type, now) for worker in body.workers],
        )
    return {"status": "ok", "count": len(body.workers)}


@router.get("/dispatch-workers")
def list_dispatch_workers():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT name, worker_type, registered_at FROM dispatcher_workers ORDER BY name",
        ).fetchall()
        return [dict(row) for row in rows]