"""Fail-closed, one-time approval and idempotency controls for money movement."""
import hashlib
import hmac
import math
import os
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

from storage_paths import data_file

_IDEMPOTENCY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


def _database_path(env):
    configured = env.get("SOVEREIGNSWARM_APPROVAL_DB", "")
    return configured or data_file("financial_approvals.sqlite3")


def reserve_financial_action(
    action: str,
    amount: float,
    approval_token: str | None,
    idempotency_key: str | None,
    *,
    enable_var: str,
    token_var: str,
    max_var: str,
    env=None,
    database_path: str | None = None,
) -> int:
    """Consume one approval token and idempotency key before an external side effect."""
    current_env = os.environ if env is None else env
    if current_env.get(enable_var) != "true":
        raise PermissionError(f"Financial action disabled: {action}")
    expected = current_env.get(token_var, "")
    if not expected or not approval_token or not hmac.compare_digest(str(approval_token), expected):
        raise PermissionError(f"Explicit approval is required: {action}")
    if (
        not isinstance(action, str)
        or not action.strip()
        or len(action) > 128
        or any(ord(character) < 32 or ord(character) == 127 for character in action)
    ):
        raise ValueError("Action name must be 1-128 printable characters")
    if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_PATTERN.fullmatch(idempotency_key):
        raise ValueError("A unique idempotency key of 8-128 safe characters is required")
    if isinstance(amount, bool):
        raise ValueError("Financial amount must be a number, not a boolean")
    try:
        amount_value = float(amount)
        max_amount = float(current_env.get(max_var, "100"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Financial amount or configured limit is invalid") from exc
    if not math.isfinite(amount_value) or amount_value < 0:
        raise ValueError("Financial amount must be finite and non-negative")
    if not math.isfinite(max_amount) or max_amount <= 0 or amount_value > max_amount:
        raise ValueError("Financial amount exceeds the configured limit")

    token_hash = hashlib.sha256(f"{token_var}:{approval_token}".encode()).hexdigest()
    path = database_path or _database_path(current_env)
    Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS financial_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                approval_token_hash TEXT NOT NULL UNIQUE,
                amount REAL NOT NULL,
                status TEXT NOT NULL,
                provider_reference TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute("BEGIN IMMEDIATE")
        now = datetime.now(timezone.utc).isoformat()
        cursor = connection.execute(
            """
            INSERT INTO financial_actions
                (action, idempotency_key, approval_token_hash, amount, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'reserved', ?, ?)
            """,
            (action, idempotency_key, token_hash, amount_value, now, now),
        )
        reservation_id = int(cursor.lastrowid)
        connection.commit()
        return reservation_id
    except sqlite3.IntegrityError as exc:
        connection.rollback()
        raise PermissionError("Approval token or idempotency key has already been consumed") from exc
    finally:
        connection.close()


def mark_financial_action(
    reservation_id: int,
    status: str,
    provider_reference: str | None = None,
    *,
    env=None,
    database_path: str | None = None,
) -> None:
    """Record the outcome without storing credentials or approval tokens."""
    if status not in {"succeeded", "failed", "unknown"}:
        raise ValueError("Invalid financial action status")
    if provider_reference is not None and (
        not isinstance(provider_reference, str)
        or len(provider_reference) > 256
        or any(ord(character) < 32 or ord(character) == 127 for character in provider_reference)
    ):
        raise ValueError("Provider reference must be at most 256 printable characters")
    current_env = os.environ if env is None else env
    path = database_path or _database_path(current_env)
    Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    try:
        now = datetime.now(timezone.utc).isoformat()
        cursor = connection.execute(
            """
            UPDATE financial_actions
            SET status = ?, provider_reference = ?, updated_at = ?
            WHERE id = ? AND status = 'reserved'
            """,
            (status, provider_reference, now, reservation_id),
        )
        if cursor.rowcount != 1:
            raise ValueError("Financial action reservation not found or already finalized")
        connection.commit()
    finally:
        connection.close()
