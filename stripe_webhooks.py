"""Fail-closed Stripe webhook authentication and durable replay protection.

This module verifies the raw request body before JSON decoding. It deliberately
does not perform payment fulfilment: callers must claim the verified event ID
in durable storage and reconcile the provider object before crediting balances.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import sqlite3
import time
from pathlib import Path

_TIMESTAMP_RE = re.compile(r"^[0-9]{1,12}$")
_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,255}$")


class WebhookVerificationError(ValueError):
    """Raised when a provider webhook cannot be authenticated safely."""


def verify_stripe_signature(
    payload: bytes,
    signature_header: str,
    secret: str,
    *,
    now: int | None = None,
    tolerance_seconds: int = 300,
) -> int:
    """Verify Stripe's timestamped HMAC-SHA256 signature over the raw body.

    Returns the signed Unix timestamp. Multiple v1 signatures are accepted to
    support secret rotation; malformed, stale, future-dated and unsigned
    requests are rejected.
    """
    if not isinstance(payload, bytes):
        raise WebhookVerificationError("Webhook payload must be raw bytes")
    if not isinstance(secret, str) or not secret.strip():
        raise WebhookVerificationError("Webhook signing secret is required")
    if not isinstance(signature_header, str) or len(signature_header) > 4096:
        raise WebhookVerificationError("Invalid Stripe signature header")
    if (
        not isinstance(tolerance_seconds, int)
        or isinstance(tolerance_seconds, bool)
        or tolerance_seconds < 1
        or tolerance_seconds > 3600
    ):
        raise WebhookVerificationError("Signature tolerance must be between 1 and 3600 seconds")

    fields: dict[str, list[str]] = {}
    for part in signature_header.split(","):
        key, separator, value = part.strip().partition("=")
        if not separator or not key or not value:
            raise WebhookVerificationError("Malformed Stripe signature header")
        fields.setdefault(key, []).append(value)

    timestamps = fields.get("t", [])
    signatures = fields.get("v1", [])
    if len(timestamps) != 1 or not signatures or any(not re.fullmatch(r"[0-9a-fA-F]{64}", item) for item in signatures):
        raise WebhookVerificationError("Missing or malformed Stripe signature")

    timestamp_text = timestamps[0]
    if not _TIMESTAMP_RE.fullmatch(timestamp_text):
        raise WebhookVerificationError("Invalid Stripe signature timestamp")
    timestamp = int(timestamp_text)
    current_time = int(time.time()) if now is None else now
    if not isinstance(current_time, int) or isinstance(current_time, bool) or current_time < 0:
        raise WebhookVerificationError("Current time must be a non-negative integer")
    if abs(current_time - timestamp) > tolerance_seconds:
        raise WebhookVerificationError("Stripe webhook timestamp is outside the allowed window")

    signed_payload = timestamp_text.encode("ascii") + b"." + payload
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, candidate.lower()) for candidate in signatures):
        raise WebhookVerificationError("Stripe webhook signature verification failed")
    return timestamp


def claim_webhook_event_once(event_id: str, database_path: str) -> bool:
    """Atomically claim a verified provider event ID exactly once.

    The caller must invoke this only after signature verification. A durable
    SQLite UNIQUE constraint makes concurrent deliveries/retries idempotent.
    Returns False for an event ID already claimed.
    """
    if not isinstance(event_id, str) or not _EVENT_ID_RE.fullmatch(event_id):
        raise ValueError("A valid provider event ID is required")
    if not isinstance(database_path, str) or not database_path.strip():
        raise ValueError("A durable webhook database path is required")

    path = Path(database_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=10)
    try:
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS processed_provider_events (
                event_id TEXT PRIMARY KEY,
                claimed_at INTEGER NOT NULL
            )
            """
        )
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            "INSERT OR IGNORE INTO processed_provider_events(event_id, claimed_at) VALUES (?, ?)",
            (event_id, int(time.time())),
        )
        connection.commit()
        return cursor.rowcount == 1
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
