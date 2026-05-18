from __future__ import annotations

from typing import Optional
import requests as req_lib
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from cairn.server.db import get_conn
from cairn.server.models import ApiToken, ApiTokenUpdate

router = APIRouter(tags=["api-tokens"])

VALID_WORKER_TYPES = {"codex", "claudecode", "pi", "mock"}


def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return key[:2] + "***"
    return key[:8] + "***"


def _row_to_token(row) -> ApiToken:
    return ApiToken(
        slot=row["slot"],
        label=row["label"],
        worker_type=row["worker_type"],
        api_key_masked=_mask_key(row["api_key"]),
        base_url=row["base_url"],
        model_name=row["model_name"],
        enabled=bool(row["enabled"]),
    )


@router.get("/api-tokens", response_model=list[ApiToken])
def list_api_tokens():
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM api_tokens ORDER BY slot").fetchall()
        return [_row_to_token(r) for r in rows]


@router.put("/api-tokens/{slot}", response_model=ApiToken)
def update_api_token(slot: int, body: ApiTokenUpdate):
    if slot not in (1, 2, 3):
        raise HTTPException(400, "slot must be 1, 2, or 3")
    if body.worker_type not in VALID_WORKER_TYPES:
        raise HTTPException(400, f"worker_type must be one of {sorted(VALID_WORKER_TYPES)}")
    with get_conn() as conn:
        # If api_key is empty/masked placeholder, keep the existing key
        existing = conn.execute("SELECT api_key FROM api_tokens WHERE slot = ?", (slot,)).fetchone()
        api_key = body.api_key
        if not api_key and existing:
            api_key = existing["api_key"]
        # If it looks like a masked key (ends with ***), keep existing
        if api_key.endswith("***") and existing:
            api_key = existing["api_key"]

        conn.execute(
            """UPDATE api_tokens
               SET label = ?, worker_type = ?, api_key = ?, base_url = ?, model_name = ?, enabled = ?
               WHERE slot = ?""",
            (body.label, body.worker_type, api_key, body.base_url, body.model_name, int(body.enabled), slot),
        )
        row = conn.execute("SELECT * FROM api_tokens WHERE slot = ?", (slot,)).fetchone()
        return _row_to_token(row)


@router.post("/api-tokens/{slot}/test")
def test_api_token(slot: int, body: Optional["TestRequest"] = None):
    if slot not in (1, 2, 3):
        raise HTTPException(400, "slot must be 1, 2, or 3")
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM api_tokens WHERE slot = ?", (slot,)).fetchone()
    if not row:
        raise HTTPException(404, "Slot not found")
    api_key = row["api_key"]
    if not api_key:
        raise HTTPException(400, "api_key must be configured before testing")

    saved_base = row["base_url"].strip().rstrip("/")
    if body and body.test_url:
        test_url = body.test_url.strip()
    elif saved_base:
        test_url = saved_base + "/models"
    else:
        raise HTTPException(400, "base_url or test_url must be provided")

    try:
        resp = req_lib.get(
            test_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=10,
        )
        if resp.status_code == 200:
            try:
                data = resp.json()
                model_ids = [m.get("id", "") for m in data.get("data", [])][:5]
            except Exception:
                model_ids = []
            return {"ok": True, "status": resp.status_code, "message": "Connection successful", "models": model_ids}
        elif resp.status_code == 401:
            return {"ok": False, "status": resp.status_code, "message": "Invalid API key (401 Unauthorized)"}
        elif resp.status_code == 403:
            return {"ok": False, "status": resp.status_code, "message": "Access denied (403 Forbidden)"}
        else:
            return {"ok": False, "status": resp.status_code, "message": f"Server returned {resp.status_code}"}
    except req_lib.exceptions.ConnectionError as e:
        return {"ok": False, "status": 0, "message": f"Connection error: {e}"}
    except req_lib.exceptions.Timeout:
        return {"ok": False, "status": 0, "message": "Request timed out (10s)"}
    except req_lib.exceptions.RequestException as e:
        return {"ok": False, "status": 0, "message": str(e)}


class TestRequest(BaseModel):
    test_url: Optional[str] = None


class WorkerRegistration(BaseModel):
    workers: list[dict]  # list of {name: str, worker_type: str}


@router.put("/dispatch-workers")
def register_dispatch_workers(body: WorkerRegistration):
    """Called by dispatcher on startup to register its worker list."""
    with get_conn() as conn:
        conn.execute("DELETE FROM dispatcher_workers")
        for w in body.workers:
            conn.execute(
                "INSERT INTO dispatcher_workers (name, worker_type, registered_at) VALUES (?, ?, datetime('now'))",
                (w.get("name", ""), w.get("worker_type", "")),
            )
    return {"ok": True, "count": len(body.workers)}


@router.get("/workers", response_model=list[str])
def list_workers():
    """Return registered dispatcher worker names for project worker assignment."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT name FROM dispatcher_workers ORDER BY name"
        ).fetchall()
        return [row["name"] for row in rows]


_WORKER_ENV_MAP = {
    # codex driver uses OpenAI Responses API (/responses), not Chat Completions.
    # Remap to pi type with openai-completions provider, which supports Chat Completions API.
    "codex": lambda t: {
        "_use_type": "pi",
        "PI_MODEL": t["model_name"],
        "PI_BASE_URL": t["base_url"],
        "PI_API_KEY": t["api_key"],
        "PI_PROVIDER_API": "openai-completions",
    },
    "claudecode": lambda t: {
        "ANTHROPIC_MODEL": t["model_name"],
        "ANTHROPIC_BASE_URL": t["base_url"],
        "ANTHROPIC_AUTH_TOKEN": t["api_key"],
    },
    "pi": lambda t: {
        "PI_MODEL": t["model_name"],
        "PI_BASE_URL": t["base_url"],
        "PI_API_KEY": t["api_key"],
        "PI_PROVIDER_API": "openai-completions",
    },
}


@router.get("/api-tokens/worker-configs")
def list_token_worker_configs():
    """Internal endpoint for dispatcher: returns full worker configs from enabled api_tokens."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM api_tokens WHERE enabled = 1 AND label != '' AND api_key != '' AND base_url != '' AND model_name != ''  ORDER BY slot"
        ).fetchall()
    result = []
    for row in rows:
        wtype = row["worker_type"]
        env_fn = _WORKER_ENV_MAP.get(wtype)
        if env_fn is None:
            continue
        env = env_fn(dict(row))
        # Allow env map to override the actual worker type (e.g. codex → pi)
        actual_type = env.pop("_use_type", wtype)
        if not all(env.values()):
            continue
        result.append({
            "name": row["label"],
            "type": actual_type,
            "task_types": ["bootstrap", "reason", "explore"],
            "max_running": 2,
            "priority": 0,
            "env": env,
        })
    return result
