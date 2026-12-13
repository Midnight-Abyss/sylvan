"""Transport-only queue envelope for Stripe inbox work.

The queue message references a durable inbox record; it never carries payment
credentials, customer payloads or instructions to mutate a balance.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

_EVENT_ID = re.compile(r"^evt_[A-Za-z0-9]{8,128}$")
_INBOX_ID = re.compile(r"^[A-Za-z0-9._:-]{16,128}$")
_EVENT_TYPE = re.compile(r"^[a-z][a-z0-9_.]{2,127}$")


def create_stripe_queue_envelope(
    *, event_id: str, event_type: str, inbox_id: str, queued_at: str | None = None
) -> dict[str, Any]:
    if not isinstance(event_id, str) or not _EVENT_ID.fullmatch(event_id):
        raise ValueError("A valid Stripe event ID is required")
    if not isinstance(event_type, str) or not _EVENT_TYPE.fullmatch(event_type):
        raise ValueError("A valid Stripe event type is required")
    if not isinstance(inbox_id, str) or not _INBOX_ID.fullmatch(inbox_id):
        raise ValueError("A valid durable inbox ID is required")
    timestamp = queued_at or datetime.now(timezone.utc).isoformat()
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Queue timestamp must be ISO-8601") from exc
    if parsed.tzinfo is None:
        raise ValueError("Queue timestamp must include a timezone")
    return {
        "version": 1,
        "type": "stripe.inbox.process",
        "event_id": event_id,
        "event_type": event_type,
        "inbox_id": inbox_id,
        "idempotency_key": f"stripe:{event_id}",
        "queued_at": parsed.astimezone(timezone.utc).isoformat(),
    }


def parse_stripe_queue_envelope(value: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("Malformed Stripe queue envelope JSON") from exc
    if not isinstance(value, dict) or value.get("version") != 1 or value.get("type") != "stripe.inbox.process":
        raise ValueError("Unsupported Stripe queue envelope")
    return create_stripe_queue_envelope(
        event_id=value.get("event_id"),
        event_type=value.get("event_type"),
        inbox_id=value.get("inbox_id"),
        queued_at=value.get("queued_at"),
    )
