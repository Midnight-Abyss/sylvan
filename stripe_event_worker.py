"""Lease-based Stripe inbox worker primitives.

These functions provide durable delivery semantics only. A worker must
reconcile the referenced Stripe object through the authenticated provider API
before recording any financial effect or marking an event complete.
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

_WORKER_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


@dataclass(frozen=True)
class ClaimedStripeEvent:
    event_id: str
    event_type: str
    payload_json: str
    attempt_count: int
    lease_owner: str
    lease_until: int


def _connect(database_path: str) -> sqlite3.Connection:
    if not isinstance(database_path, str) or not database_path.strip():
        raise ValueError("A durable webhook database path is required")
    path = Path(database_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=10)
    connection.execute("PRAGMA busy_timeout = 10000")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS stripe_event_inbox (
            event_id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'processing', 'processed', 'failed')),
            received_at INTEGER NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            lease_owner TEXT,
            lease_until INTEGER,
            last_error TEXT,
            next_attempt_at INTEGER
        )
        """
    )
    columns = {row[1] for row in connection.execute("PRAGMA table_info(stripe_event_inbox)")}
    additions = {
        "attempt_count": "INTEGER NOT NULL DEFAULT 0",
        "lease_owner": "TEXT",
        "lease_until": "INTEGER",
        "last_error": "TEXT",
        "next_attempt_at": "INTEGER",
    }
    for name, declaration in additions.items():
        if name not in columns:
            connection.execute(f"ALTER TABLE stripe_event_inbox ADD COLUMN {name} {declaration}")
    return connection


def claim_pending_stripe_events(
    database_path: str,
    worker_id: str,
    *,
    limit: int = 10,
    lease_seconds: int = 60,
    max_attempts: int = 5,
    retry_base_seconds: int = 5,
    retry_max_seconds: int = 3600,
    now: int | None = None,
) -> list[ClaimedStripeEvent]:
    """Atomically lease pending events and reclaim expired worker leases."""
    if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
        raise ValueError("A valid worker ID is required")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("Worker batch limit must be between 1 and 100")
    if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or not 5 <= lease_seconds <= 3600:
        raise ValueError("Lease duration must be between 5 and 3600 seconds")
    if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= 100:
        raise ValueError("max_attempts must be between 1 and 100")
    if not isinstance(retry_base_seconds, int) or isinstance(retry_base_seconds, bool) or not 1 <= retry_base_seconds <= 3600:
        raise ValueError("retry_base_seconds must be between 1 and 3600")
    if not isinstance(retry_max_seconds, int) or isinstance(retry_max_seconds, bool) or not retry_base_seconds <= retry_max_seconds <= 86400:
        raise ValueError("retry_max_seconds must be between retry_base_seconds and 86400")
    current = int(time.time()) if now is None else now
    if not isinstance(current, int) or isinstance(current, bool) or current < 0:
        raise ValueError("Current time must be a non-negative integer")

    connection = _connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            UPDATE stripe_event_inbox
            SET status = CASE WHEN attempt_count >= ? THEN 'failed' ELSE 'pending' END,
                lease_owner = NULL,
                next_attempt_at = CASE
                    WHEN attempt_count >= ? THEN NULL
                    ELSE lease_until + MIN(?, ? * (1 << MIN(attempt_count - 1, 20)))
                END,
                last_error = CASE
                    WHEN attempt_count >= ? THEN 'worker lease expired; retry limit exhausted'
                    ELSE 'worker lease expired'
                END,
                lease_until = NULL
            WHERE status = 'processing' AND lease_until IS NOT NULL AND lease_until <= ?
            """,
            (max_attempts, max_attempts, retry_max_seconds, retry_base_seconds, max_attempts, current),
        )
        rows = connection.execute(
            """
            SELECT event_id, event_type, payload_json, attempt_count
            FROM stripe_event_inbox
            WHERE status = 'pending'
              AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
            ORDER BY received_at ASC, event_id ASC
            LIMIT ?
            """,
            (current, limit),
        ).fetchall()
        lease_until = current + lease_seconds
        claimed: list[ClaimedStripeEvent] = []
        for event_id, event_type, payload_json, attempts in rows:
            updated = connection.execute(
                """
                UPDATE stripe_event_inbox
                SET status = 'processing', lease_owner = ?, lease_until = ?,
                    attempt_count = attempt_count + 1
                WHERE event_id = ? AND status = 'pending'
                """,
                (worker_id, lease_until, event_id),
            )
            if updated.rowcount == 1:
                claimed.append(
                    ClaimedStripeEvent(event_id, event_type, payload_json, attempts + 1, worker_id, lease_until)
                )
        connection.commit()
        return claimed
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def complete_stripe_event(
    database_path: str,
    event_id: str,
    worker_id: str,
    *,
    now: int | None = None,
) -> bool:
    """Mark an event processed only while the worker's lease is active."""
    current = int(time.time()) if now is None else now
    if not isinstance(current, int) or isinstance(current, bool) or current < 0:
        raise ValueError("Current time must be a non-negative integer")
    connection = _connect(database_path)
    try:
        cursor = connection.execute(
            """
            UPDATE stripe_event_inbox
            SET status = 'processed', lease_owner = NULL, lease_until = NULL, last_error = NULL
            WHERE event_id = ? AND status = 'processing' AND lease_owner = ?
              AND lease_until IS NOT NULL AND lease_until > ?
            """,
            (event_id, worker_id, current),
        )
        connection.commit()
        return cursor.rowcount == 1
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def fail_stripe_event(
    database_path: str,
    event_id: str,
    worker_id: str,
    error: str,
    *,
    max_attempts: int = 5,
    retry_base_seconds: int = 5,
    retry_max_seconds: int = 3600,
    now: int | None = None,
) -> str | None:
    """Release a failed lease for retry or move it to terminal failed state."""
    if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= 100:
        raise ValueError("max_attempts must be between 1 and 100")
    if not isinstance(retry_base_seconds, int) or isinstance(retry_base_seconds, bool) or not 1 <= retry_base_seconds <= 3600:
        raise ValueError("retry_base_seconds must be between 1 and 3600")
    if not isinstance(retry_max_seconds, int) or isinstance(retry_max_seconds, bool) or not retry_base_seconds <= retry_max_seconds <= 86400:
        raise ValueError("retry_max_seconds must be between retry_base_seconds and 86400")
    current = int(time.time()) if now is None else now
    if not isinstance(current, int) or isinstance(current, bool) or current < 0:
        raise ValueError("Current time must be a non-negative integer")
    safe_error = str(error)[:500]
    connection = _connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT attempt_count FROM stripe_event_inbox
            WHERE event_id = ? AND status = 'processing' AND lease_owner = ?
              AND lease_until IS NOT NULL AND lease_until > ?
            """,
            (event_id, worker_id, current),
        ).fetchone()
        if row is None:
            connection.rollback()
            return None
        status = "failed" if row[0] >= max_attempts else "pending"
        retry_delay = min(retry_max_seconds, retry_base_seconds * (2 ** min(row[0] - 1, 20)))
        next_attempt_at = current + retry_delay if status == "pending" else None
        connection.execute(
            """
            UPDATE stripe_event_inbox
            SET status = ?, lease_owner = NULL, lease_until = NULL, last_error = ?,
                next_attempt_at = ?
            WHERE event_id = ? AND status = 'processing' AND lease_owner = ?
              AND lease_until IS NOT NULL AND lease_until > ?
            """,
            (status, safe_error, next_attempt_at, event_id, worker_id, current),
        )
        connection.commit()
        return status
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
