from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

DEFAULT_DB = Path.home() / ".local" / "share" / "cairn" / "cairn.db"

_db_path: Path | None = None

SCHEMA = """\
CREATE TABLE IF NOT EXISTS settings (
    intent_timeout INTEGER NOT NULL DEFAULT 15,
    reason_timeout INTEGER NOT NULL DEFAULT 15
);

INSERT OR IGNORE INTO settings (rowid, intent_timeout, reason_timeout) VALUES (1, 15, 15);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT 'web',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    reason_worker TEXT,
    reason_trigger TEXT,
    reason_started_at TEXT,
    reason_last_heartbeat_at TEXT
);

CREATE TABLE IF NOT EXISTS facts (
    id TEXT NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    PRIMARY KEY (id, project_id)
);

CREATE TABLE IF NOT EXISTS intents (
    id TEXT NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    to_fact_id TEXT,
    description TEXT NOT NULL,
    creator TEXT NOT NULL,
    worker TEXT,
    last_heartbeat_at TEXT,
    created_at TEXT NOT NULL,
    concluded_at TEXT,
    PRIMARY KEY (id, project_id)
);

CREATE TABLE IF NOT EXISTS intent_sources (
    intent_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    fact_id TEXT NOT NULL,
    PRIMARY KEY (intent_id, project_id, fact_id),
    FOREIGN KEY (intent_id, project_id) REFERENCES intents(id, project_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS hints (
    id TEXT NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    creator TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (id, project_id)
);

CREATE TABLE IF NOT EXISTS counters (
    name TEXT PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0
);

INSERT OR IGNORE INTO counters (name, value) VALUES ('project', 0);

CREATE TABLE IF NOT EXISTS scoped_counters (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    value INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project_id, kind)
);

CREATE TABLE IF NOT EXISTS dispatcher_workers (
    name TEXT PRIMARY KEY,
    worker_type TEXT NOT NULL DEFAULT '',
    registered_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL DEFAULT 'global',
    project_id TEXT,
    content TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'human',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS project_memory_loads (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    PRIMARY KEY (project_id, memory_id)
);

CREATE TABLE IF NOT EXISTS vulns (
    id TEXT NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'medium',
    description TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    invalid_reason TEXT NOT NULL DEFAULT '',
    reported_by TEXT NOT NULL DEFAULT '',
    reviewed_by TEXT NOT NULL DEFAULT '',
    review_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (id, project_id)
);

CREATE TABLE IF NOT EXISTS task_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_type TEXT NOT NULL,
    worker TEXT NOT NULL,
    intent_id TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    intent_id TEXT,
    worker TEXT NOT NULL,
    tool TEXT NOT NULL,
    input TEXT NOT NULL DEFAULT '',
    output TEXT NOT NULL DEFAULT '',
    exit_code INTEGER,
    action_key TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_type TEXT NOT NULL,
    worker TEXT NOT NULL,
    worker_type TEXT NOT NULL DEFAULT '',
    intent_id TEXT,
    outcome TEXT NOT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


def configure(path: Path) -> None:
    global _db_path
    if _db_path is not None:
        return
    _db_path = path
    _db_path.parent.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        # migrate: add preferred_worker column if not exists
        cols = {row[1] for row in conn.execute("PRAGMA table_info(projects)").fetchall()}
        if "preferred_worker" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN preferred_worker TEXT")
        # migrate: add target_type column if not exists
        if "target_type" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN target_type TEXT NOT NULL DEFAULT 'web'")
        # migrate: create dispatcher_workers table if not exists
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "dispatcher_workers" not in tables:
            conn.execute("""
                CREATE TABLE dispatcher_workers (
                    name TEXT PRIMARY KEY,
                    worker_type TEXT NOT NULL DEFAULT '',
                    registered_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
        if "vulns" not in tables:
            conn.execute("""
                CREATE TABLE vulns (
                    id TEXT NOT NULL,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    severity TEXT NOT NULL DEFAULT 'medium',
                    description TEXT NOT NULL,
                    evidence TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    invalid_reason TEXT NOT NULL DEFAULT '',
                    reported_by TEXT NOT NULL DEFAULT '',
                    reviewed_by TEXT NOT NULL DEFAULT '',
                    review_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (id, project_id)
                )
            """)
        else:
            vuln_cols = {row[1] for row in conn.execute("PRAGMA table_info(vulns)").fetchall()}
            if "evidence" not in vuln_cols:
                conn.execute("ALTER TABLE vulns ADD COLUMN evidence TEXT NOT NULL DEFAULT ''")
            if "status" not in vuln_cols:
                conn.execute("ALTER TABLE vulns ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
            if "invalid_reason" not in vuln_cols:
                conn.execute("ALTER TABLE vulns ADD COLUMN invalid_reason TEXT NOT NULL DEFAULT ''")
            if "reported_by" not in vuln_cols:
                conn.execute("ALTER TABLE vulns ADD COLUMN reported_by TEXT NOT NULL DEFAULT ''")
            if "reviewed_by" not in vuln_cols:
                conn.execute("ALTER TABLE vulns ADD COLUMN reviewed_by TEXT NOT NULL DEFAULT ''")
            if "review_reason" not in vuln_cols:
                conn.execute("ALTER TABLE vulns ADD COLUMN review_reason TEXT NOT NULL DEFAULT ''")
            if "created_at" not in vuln_cols:
                conn.execute("ALTER TABLE vulns ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
            if "updated_at" not in vuln_cols:
                conn.execute("ALTER TABLE vulns ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE vulns SET severity='ignore', status='open' WHERE status='invalid'")
        # migrate: create task_usage table if not exists
        if "task_usage" not in tables:
            conn.execute("""
                CREATE TABLE task_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    task_type TEXT NOT NULL,
                    worker TEXT NOT NULL,
                    intent_id TEXT,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
            """)
        # migrate: create report_cache table if not exists
        if "report_cache" not in tables:
            conn.execute("""
                CREATE TABLE report_cache (
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    mode TEXT NOT NULL DEFAULT 'llm',
                    status TEXT NOT NULL DEFAULT 'pending',
                    content TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, mode)
                )
            """)
        # migrate: create memories table if not exists
        if "memories" not in tables:
            conn.execute("""
                CREATE TABLE memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL DEFAULT 'global',
                    project_id TEXT,
                    content TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    source TEXT NOT NULL DEFAULT 'human',
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
        # migrate: create project_memory_loads table if not exists
        if "project_memory_loads" not in tables:
            conn.execute("""
                CREATE TABLE project_memory_loads (
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
                    PRIMARY KEY (project_id, memory_id)
                )
            """)
        # migrate: create task_actions table if not exists
        if "task_actions" not in tables:
            conn.execute("""
                CREATE TABLE task_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    intent_id TEXT,
                    worker TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    input TEXT NOT NULL DEFAULT '',
                    output TEXT NOT NULL DEFAULT '',
                    exit_code INTEGER,
                    action_key TEXT,
                    created_at TEXT NOT NULL
                )
            """)
        else:
            action_cols = {row[1] for row in conn.execute("PRAGMA table_info(task_actions)").fetchall()}
            if "action_key" not in action_cols:
                conn.execute("ALTER TABLE task_actions ADD COLUMN action_key TEXT")
        conn.execute("DROP INDEX IF EXISTS idx_task_actions_action_key_unique")
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_task_actions_action_key_unique
            ON task_actions(project_id, intent_id, worker, action_key)
            WHERE action_key IS NOT NULL
        """)
        # migrate: create task_runs table if not exists
        if "task_runs" not in tables:
            conn.execute("""
                CREATE TABLE task_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    task_type TEXT NOT NULL,
                    worker TEXT NOT NULL,
                    worker_type TEXT NOT NULL DEFAULT '',
                    intent_id TEXT,
                    outcome TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
            """)


@contextmanager
def get_conn() -> Generator[sqlite3.Connection, None, None]:
    assert _db_path is not None
    conn = sqlite3.connect(str(_db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
