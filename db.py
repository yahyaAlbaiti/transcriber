"""SQLite-backed Job history.

The database is a status mirror, never a source of execution state: a Job's
worker lives in memory and cannot be resumed after a restart. On startup every
Job left in `queued` or a running stage is marked `interrupted`.

All access goes through one connection guarded by a lock. That keeps writes
from the worker thread serialized with reads from request handlers and avoids
opening a connection per poll.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

# Stages that mean "a worker thread was responsible for this Job".
ACTIVE_STAGES = ("queued", "extract", "transcribe", "polish", "structure",
                 "summary", "export")

# Terminal stages never recover on restart. `cancelled` is explicit user intent
# (cooperative cancel between stages), so recovery must leave it alone.
TERMINAL_STAGES = ("done", "error", "interrupted", "cancelled")

INTERRUPTED_DETAIL = "Server restarted before this Job finished; it was not resumed."
INTERRUPTED_ERROR = "interrupted"

_conn: sqlite3.Connection | None = None
_path: Path | None = None
_lock = threading.RLock()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init(path: Path) -> None:
    """Open (or create) the database and apply the schema."""
    global _conn, _path
    path = Path(path)
    with _lock:
        if _conn is not None and _path == path:
            return
        if _conn is not None:
            _conn.close()
            _conn = None
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version "
            "(version INTEGER NOT NULL)")
        row = conn.execute(
            "SELECT version FROM schema_version LIMIT 1").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO schema_version (version) VALUES (?)",
                (SCHEMA_VERSION,))
        elif row["version"] != SCHEMA_VERSION:
            conn.close()
            raise RuntimeError(
                f"database schema {row['version']} != expected {SCHEMA_VERSION}")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS jobs (
                   id TEXT PRIMARY KEY,
                   filename TEXT NOT NULL,
                   created_at TEXT NOT NULL,
                   stage TEXT NOT NULL,
                   progress REAL NOT NULL DEFAULT 0,
                   detail TEXT NOT NULL DEFAULT '',
                   error TEXT,
                   result_json TEXT,
                   position INTEGER NOT NULL DEFAULT 0
               )""")
        conn.commit()
        _conn, _path = conn, path


def close() -> None:
    global _conn, _path
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn, _path = None, None


def save_job(job: Any) -> None:
    """Write-through mirror of a JobState (the callback injected by app.py)."""
    if _conn is None:
        return
    result_json = json.dumps(job.result, ensure_ascii=False) if job.result else None
    with _lock:
        _conn.execute(
            """INSERT INTO jobs
                   (id, filename, created_at, stage, progress, detail, error,
                    result_json, position)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                   filename = excluded.filename,
                   stage = excluded.stage,
                   progress = excluded.progress,
                   detail = excluded.detail,
                   error = excluded.error,
                   result_json = excluded.result_json,
                   position = excluded.position""",
            (job.job_id, job.filename, job.created_at, job.stage, job.progress,
             job.detail, job.error, result_json, job.position))
        _conn.commit()


def get_job(job_id: str) -> dict[str, Any] | None:
    if _conn is None:
        return None
    with _lock:
        row = _conn.execute(
            "SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_dict(row) if row is not None else None


def list_jobs(limit: int = 50) -> list[dict[str, Any]]:
    if _conn is None:
        return []
    limit = max(1, min(int(limit), 200))
    with _lock:
        rows = _conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,)).fetchall()
    return [_row_to_dict(row) for row in rows]


def delete_job(job_id: str) -> bool:
    """Remove one Job record; used when a queued Job is cancelled."""
    if _conn is None:
        return False
    with _lock:
        cur = _conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        _conn.commit()
        return cur.rowcount > 0


def recover_interrupted() -> int:
    """Mark Jobs that were active when the process died as interrupted."""
    if _conn is None:
        return 0
    placeholders = ", ".join("?" for _ in ACTIVE_STAGES)
    with _lock:
        cur = _conn.execute(
            f"""UPDATE jobs
                   SET stage = 'interrupted', detail = ?, error = ?
                 WHERE stage IN ({placeholders})""",
            (INTERRUPTED_DETAIL, INTERRUPTED_ERROR, *ACTIVE_STAGES))
        _conn.commit()
        return cur.rowcount


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    raw = data.pop("result_json", None)
    try:
        data["result"] = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        data["result"] = {}
    return data
