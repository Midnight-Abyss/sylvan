"""Durable inbox boundary for authenticated Stripe webhook deliveries.

The HTTP adapter must pass the exact raw request bytes and Stripe-Signature
header. This module authenticates before parsing, then persists an immutable
event envelope as pending work. It does not fulfil payments or credit balances.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stripe_webhooks import WebhookVerificationError, verify_stripe_signature

_EVENT_ID = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,255}$")
_EVENT_TYPE = re.compile(r"^[a-z][a-z0-9_.]{0,127}$")


class StripeEventFormatError(ValueError):
    """Raised when an authenticated payload is not a valid event envelope."""


@dataclass(frozen=True)
class InboxResult:
    event_id: str
    event_type: str
    inserted: bool
    status: str = "pending"


def store_verified_stripe_event(
    raw_body: bytes,
    signature_header: str,
    signing_secret: str,
    database_path: str,
    *,
    now: int | None = None,
) -> InboxResult:
    """Authenticate and durably enqueue one Stripe event.

    Duplicate deliveries are acknowledged as already stored. The database
    uniqueness constraint makes concurrent deliveries idempotent. Processing
    remains a separate worker concern so a crash cannot silently consume an
    event before its business operation has completed.
    """
    if not isinstance(database_path, str) or not database_path.strip():
        raise ValueError("A durable inbox database path is required")

    verify_stripe_signature(
        raw_body, signature_header, signing_secret, now=now
    )

    try:
        event: Any = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StripeEventFormatError("Authenticated event body is not valid UTF-8 JSON") from exc

    if not isinstance(event, dict):
        raise StripeEventFormatError("Stripe event must be a JSON object")

    event_id = event.get("id")
    event_type = event.get("type")
    if not isinstance(event_id, str) or not _EVENT_ID.fullmatch(event_id):
        raise StripeEventFormatError("Stripe event ID is missing or invalid")
    if not isinstance(event_type, str) or not _EVENT_TYPE.fullmatch(event_type):
        raise StripeEventFormatError("Stripe event type is missing or invalid")

    path = Path(database_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=10)
    try:
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS stripe_event_inbox (
                event_id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('pending', 'processing', 'processed', 'failed')),
                received_at INTEGER NOT NULL
            )
            """
        )
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO stripe_event_inbox
                (event_id, event_type, payload_json, status, received_at)
            VALUES (?, ?, ?, 'pending', ?)
            """,
            (event_id, event_type, json.dumps(event, separators=(",", ":"), sort_keys=True), int(time.time())),
        )
        connection.commit()
        return InboxResult(event_id, event_type, cursor.rowcount == 1)
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
