"""Lease-based Stripe inbox worker primitives.

These functions provide durable delivery semantics only. A worker must
reconcile the referenced Stripe object through the authenticated provider API
before recording any financial effect or marking an event complete.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable, Mapping

from stripe_event_storage import connect_private_sqlite

_WORKER_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


@dataclass(frozen=True)
class ClaimedStripeEvent:
    event_id: str
    event_type: str
    payload_json: str
    attempt_count: int
    lease_owner: str
    lease_until: int


@dataclass(frozen=True)
class StripeReconciliationEvidence:
    event_id: str
    object_type: str
    object_id: str
    provider_status: str
    amount: int
    currency: str
    livemode: bool
    evidence_sha256: str
    reconciled_at: int


_RECONCILABLE_EVENTS = {
    "checkout.session.completed": ("checkout.session", "amount_total", "complete"),
    "payment_intent.succeeded": ("payment_intent", "amount_received", "succeeded"),
    "charge.succeeded": ("charge", "amount", "succeeded"),
}


def _connect(database_path: str) -> sqlite3.Connection:
    if not isinstance(database_path, str) or not database_path.strip():
        raise ValueError("A durable webhook database path is required")
    connection = connect_private_sqlite(database_path)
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
                    ELSE ? + MIN(?, ? * (1 << MIN(MAX(attempt_count - 1, 0), 20)))
                END,
                last_error = CASE
                    WHEN attempt_count >= ? THEN 'worker lease expired; retry limit exhausted'
                    ELSE 'worker lease expired'
                END,
                lease_until = NULL
            WHERE status = 'processing' AND (lease_until IS NULL OR lease_until <= ?)
            """,
            (max_attempts, max_attempts, current, retry_max_seconds, retry_base_seconds, max_attempts, current),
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
    attempt_count: int,
    now: int | None = None,
) -> bool:
    """Mark an event processed only for the exact active lease generation."""
    if not isinstance(attempt_count, int) or isinstance(attempt_count, bool) or attempt_count < 1:
        raise ValueError("attempt_count must be a positive integer")
    current = int(time.time()) if now is None else now
    if not isinstance(current, int) or isinstance(current, bool) or current < 0:
        raise ValueError("Current time must be a non-negative integer")
    connection = _connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        evidence_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'stripe_event_reconciliation'"
        ).fetchone()
        if evidence_table is None:
            connection.rollback()
            return False
        evidence = connection.execute(
            "SELECT 1 FROM stripe_event_reconciliation WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if evidence is None:
            connection.rollback()
            return False
        cursor = connection.execute(
            """
            UPDATE stripe_event_inbox
            SET status = 'processed', lease_owner = NULL, lease_until = NULL,
                last_error = NULL, next_attempt_at = NULL
            WHERE event_id = ? AND status = 'processing' AND lease_owner = ?
              AND attempt_count = ? AND lease_until IS NOT NULL AND lease_until > ?
            """,
            (event_id, worker_id, attempt_count, current),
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
    attempt_count: int,
    now: int | None = None,
) -> str | None:
    """Release only the exact claimed lease generation for retry or failure."""
    if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= 100:
        raise ValueError("max_attempts must be between 1 and 100")
    if not isinstance(retry_base_seconds, int) or isinstance(retry_base_seconds, bool) or not 1 <= retry_base_seconds <= 3600:
        raise ValueError("retry_base_seconds must be between 1 and 3600")
    if not isinstance(retry_max_seconds, int) or isinstance(retry_max_seconds, bool) or not retry_base_seconds <= retry_max_seconds <= 86400:
        raise ValueError("retry_max_seconds must be between retry_base_seconds and 86400")
    current = int(time.time()) if now is None else now
    if not isinstance(current, int) or isinstance(current, bool) or current < 0:
        raise ValueError("Current time must be a non-negative integer")
    if not isinstance(attempt_count, int) or isinstance(attempt_count, bool) or attempt_count < 1:
        raise ValueError("attempt_count must be a positive integer")
    safe_error = str(error)[:500]
    connection = _connect(database_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT attempt_count FROM stripe_event_inbox
            WHERE event_id = ? AND status = 'processing' AND lease_owner = ?
              AND attempt_count = ? AND lease_until IS NOT NULL AND lease_until > ?
            """,
            (event_id, worker_id, attempt_count, current),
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
              AND attempt_count = ?
              AND lease_until IS NOT NULL AND lease_until > ?
            """,
            (status, safe_error, next_attempt_at, event_id, worker_id, attempt_count, current),
        )
        connection.commit()
        return status
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def reconcile_claimed_stripe_event(
    database_path: str,
    claimed: ClaimedStripeEvent,
    retrieve_object: Callable[[str, str], Mapping],
    *,
    now: int | None = None,
) -> StripeReconciliationEvidence | None:
    """Reconcile a leased event against an authoritative, read-only Stripe object lookup.

    The callback must retrieve the object from Stripe over an authenticated API
    client. This function records reconciliation evidence and completes the
    inbox lease atomically; it never credits wallets, recognizes revenue, or
    initiates payouts.
    """
    current = int(time.time()) if now is None else now
    if not isinstance(current, int) or isinstance(current, bool) or current < 0:
        raise ValueError("Current time must be a non-negative integer")
    if not isinstance(claimed, ClaimedStripeEvent):
        raise ValueError("A claimed Stripe event is required")
    if not callable(retrieve_object):
        raise ValueError("An authoritative Stripe object retrieval callback is required")

    specification = _RECONCILABLE_EVENTS.get(claimed.event_type)
    if specification is None:
        raise ValueError("Stripe event type has no verified reconciliation contract")
    expected_type, amount_field, expected_status = specification

    try:
        event = json.loads(claimed.payload_json)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Claimed Stripe event payload is invalid") from exc
    if not isinstance(event, dict) or event.get("id") != claimed.event_id or event.get("type") != claimed.event_type:
        raise ValueError("Claimed event identity does not match its persisted envelope")

    event_data = event.get("data")
    event_object = event_data.get("object") if isinstance(event_data, dict) else None
    if not isinstance(event_object, dict):
        raise ValueError("Stripe event has no object snapshot")
    object_id = event_object.get("id")
    if event_object.get("object") != expected_type or not isinstance(object_id, str) or not object_id:
        raise ValueError("Stripe event object identity is invalid")

    provider_object = retrieve_object(expected_type, object_id)
    if not isinstance(provider_object, Mapping):
        raise ValueError("Stripe API lookup did not return an object")
    if provider_object.get("id") != object_id or provider_object.get("object") != expected_type:
        raise ValueError("Stripe API object identity does not match the event")
    if not isinstance(event.get("livemode"), bool) or not isinstance(provider_object.get("livemode"), bool):
        raise ValueError("Stripe livemode provenance is missing")
    if provider_object["livemode"] is not event["livemode"]:
        raise ValueError("Stripe event and retrieved object belong to different modes")

    if expected_type == "checkout.session":
        if provider_object.get("status") != expected_status or provider_object.get("payment_status") != "paid":
            raise ValueError("Checkout session is not authoritatively complete and paid")
        provider_status = "complete:paid"
    elif expected_type == "charge":
        if provider_object.get("status") != expected_status or provider_object.get("paid") is not True:
            raise ValueError("Charge is not authoritatively succeeded and paid")
        provider_status = "succeeded:paid"
    else:
        if provider_object.get("status") != expected_status:
            raise ValueError("PaymentIntent is not authoritatively succeeded")
        provider_status = expected_status

    event_amount = event_object.get(amount_field)
    provider_amount = provider_object.get(amount_field)
    if (
        not isinstance(event_amount, int) or isinstance(event_amount, bool) or event_amount < 0
        or not isinstance(provider_amount, int) or isinstance(provider_amount, bool)
        or provider_amount != event_amount
    ):
        raise ValueError("Stripe amount does not match the authoritative provider object")
    event_currency = event_object.get("currency")
    provider_currency = provider_object.get("currency")
    if (
        not isinstance(event_currency, str) or re.fullmatch(r"[A-Za-z]{3}", event_currency) is None
        or not isinstance(provider_currency, str) or re.fullmatch(r"[A-Za-z]{3}", provider_currency) is None
        or provider_currency.lower() != event_currency.lower()
    ):
        raise ValueError("Stripe currency does not match the authoritative provider object")

    provider_payload = json.dumps(
        dict(provider_object), sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    evidence_hash = hashlib.sha256(provider_payload).hexdigest()
    evidence = StripeReconciliationEvidence(
        event_id=claimed.event_id,
        object_type=expected_type,
        object_id=object_id,
        provider_status=provider_status,
        amount=provider_amount,
        currency=provider_currency.lower(),
        livemode=provider_object["livemode"],
        evidence_sha256=evidence_hash,
        reconciled_at=current,
    )

    connection = _connect(database_path)
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS stripe_event_reconciliation (
                event_id TEXT PRIMARY KEY,
                object_type TEXT NOT NULL,
                object_id TEXT NOT NULL,
                provider_status TEXT NOT NULL,
                amount INTEGER NOT NULL,
                currency TEXT NOT NULL,
                livemode INTEGER NOT NULL CHECK (livemode IN (0, 1)),
                evidence_sha256 TEXT NOT NULL,
                reconciled_at INTEGER NOT NULL
            )
            """
        )
        connection.execute("BEGIN IMMEDIATE")
        lease = connection.execute(
            """
            SELECT 1 FROM stripe_event_inbox
            WHERE event_id = ? AND status = 'processing'
              AND lease_owner = ? AND attempt_count = ?
              AND lease_until IS NOT NULL AND lease_until > ?
            """,
            (claimed.event_id, claimed.lease_owner, claimed.attempt_count, current),
        ).fetchone()
        if lease is None:
            connection.rollback()
            return None

        connection.execute(
            """
            INSERT OR IGNORE INTO stripe_event_reconciliation
                (event_id, object_type, object_id, provider_status, amount,
                 currency, livemode, evidence_sha256, reconciled_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                evidence.event_id, evidence.object_type, evidence.object_id,
                evidence.provider_status, evidence.amount, evidence.currency,
                int(evidence.livemode), evidence.evidence_sha256, evidence.reconciled_at,
            ),
        )
        stored = connection.execute(
            "SELECT evidence_sha256 FROM stripe_event_reconciliation WHERE event_id = ?",
            (claimed.event_id,),
        ).fetchone()
        if stored is None or stored[0] != evidence.evidence_sha256:
            connection.rollback()
            raise ValueError("Existing reconciliation evidence conflicts with the provider response")

        updated = connection.execute(
            """
            UPDATE stripe_event_inbox
            SET status = 'processed', lease_owner = NULL, lease_until = NULL,
                last_error = NULL, next_attempt_at = NULL
            WHERE event_id = ? AND status = 'processing' AND lease_owner = ?
              AND attempt_count = ? AND lease_until IS NOT NULL AND lease_until > ?
            """,
            (claimed.event_id, claimed.lease_owner, claimed.attempt_count, current),
        )
        if updated.rowcount != 1:
            connection.rollback()
            return None
        connection.commit()
        return evidence
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def process_pending_stripe_events(
    database_path: str,
    worker_id: str,
    retrieve_object: Callable[[str, str], Mapping],
    *,
    limit: int = 10,
    lease_seconds: int = 60,
    max_attempts: int = 5,
    retry_base_seconds: int = 5,
    retry_max_seconds: int = 3600,
    now: int | None = None,
) -> dict[str, int]:
    """Claim and reconcile a bounded batch without performing financial writes.

    Exceptions are recorded by type only. Provider response bodies, request
    headers and exception messages are deliberately excluded from inbox logs.
    """
    claimed_events = claim_pending_stripe_events(
        database_path,
        worker_id,
        limit=limit,
        lease_seconds=lease_seconds,
        max_attempts=max_attempts,
        retry_base_seconds=retry_base_seconds,
        retry_max_seconds=retry_max_seconds,
        now=now,
    )
    result = {"claimed": len(claimed_events), "processed": 0, "retry": 0, "failed": 0, "lease_lost": 0}
    for claimed in claimed_events:
        try:
            evidence = reconcile_claimed_stripe_event(
                database_path, claimed, retrieve_object, now=now
            )
            if evidence is None:
                result["lease_lost"] += 1
            else:
                result["processed"] += 1
        except Exception as exc:
            safe_error = f"reconciliation_error:{type(exc).__name__}"
            status = fail_stripe_event(
                database_path,
                claimed.event_id,
                worker_id,
                safe_error,
                max_attempts=max_attempts,
                retry_base_seconds=retry_base_seconds,
                retry_max_seconds=retry_max_seconds,
                attempt_count=claimed.attempt_count,
                now=now,
            )
            if status == "pending":
                result["retry"] += 1
            elif status == "failed":
                result["failed"] += 1
            else:
                result["lease_lost"] += 1
    return result
