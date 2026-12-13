"""Worker orchestration for authenticated Stripe event reconciliation.

This module completes inbox events only after fetching and validating the
provider's current object state. It deliberately performs no financial effects.
"""
from __future__ import annotations

import json
from typing import Any

from stripe_event_worker import (
    ClaimedStripeEvent,
    fail_stripe_event,
    persist_stripe_reconciliation_and_complete,
)
from stripe_provider import fetch_and_validate_stripe_event_object


def process_claimed_stripe_event(
    database_path: str,
    claimed: ClaimedStripeEvent,
    stripe_client: Any,
    *,
    now: int | None = None,
    max_attempts: int = 5,
) -> str:
    """Fetch, validate and atomically persist evidence for one leased event.

    Returns processed, pending, failed or lease_lost. Provider exceptions are
    reduced to their class name before entering the inbox log.
    """
    try:
        event = json.loads(claimed.payload_json)
        if not isinstance(event, dict) or event.get("id") != claimed.event_id:
            raise ValueError("stored_event_identity_invalid")
        if event.get("type") != claimed.event_type:
            raise ValueError("stored_event_type_invalid")
        evidence = fetch_and_validate_stripe_event_object(event, stripe_client)
        completed = persist_stripe_reconciliation_and_complete(
            database_path,
            claimed.event_id,
            claimed.lease_owner,
            evidence,
            now=now,
        )
        return "processed" if completed else "lease_lost"
    except Exception as exc:
        status = fail_stripe_event(
            database_path,
            claimed.event_id,
            claimed.lease_owner,
            f"reconciliation_failed:{type(exc).__name__}",
            max_attempts=max_attempts,
            now=now,
        )
        return status or "lease_lost"
