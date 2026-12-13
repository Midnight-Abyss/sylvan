"""HTTP-adapter-neutral Stripe webhook handler.

A framework route should read request.body() as raw bytes, pass the
Stripe-Signature header unchanged, and map the returned tuple to its response.
No payment fulfilment or payout side effect occurs in this handler.
"""
from __future__ import annotations

import sqlite3

from stripe_event_ingress import StripeEventFormatError, store_verified_stripe_event
from stripe_webhooks import WebhookVerificationError


def handle_stripe_webhook(
    raw_body: bytes,
    signature_header: str,
    signing_secret: str,
    database_path: str,
) -> tuple[int, dict[str, object]]:
    """Authenticate and durably enqueue a Stripe event.

    Returns 200 for both first delivery and authenticated duplicate delivery,
    400 for invalid signature/payload, and 503 when durable storage is
    unavailable. A 200 means accepted into the inbox, not payment settlement.
    """
    try:
        result = store_verified_stripe_event(
            raw_body,
            signature_header,
            signing_secret,
            database_path,
        )
    except WebhookVerificationError:
        return 400, {"accepted": False, "error": "invalid_webhook_signature"}
    except StripeEventFormatError:
        return 400, {"accepted": False, "error": "invalid_event_payload"}
    except (OSError, RuntimeError, sqlite3.Error):
        return 503, {"accepted": False, "error": "webhook_inbox_unavailable"}

    return 200, {
        "accepted": True,
        "event_id": result.event_id,
        "duplicate": not result.inserted,
        "status": "pending",
    }
