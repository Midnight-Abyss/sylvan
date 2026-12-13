"""Conservative validation of Stripe webhook events against fetched provider objects.

This module has no network or financial side effects. Callers must fetch the
object using an authenticated Stripe client, then validate it here before
marking the inbox event complete or allowing downstream financial processing.
"""
from __future__ import annotations

from typing import Any


class StripeReconciliationError(ValueError):
    """Raised when a provider object cannot substantiate its webhook event."""


_EVENT_RULES = {
    "payment_intent.succeeded": ("payment_intent", "succeeded"),
    "invoice.paid": ("invoice", "paid"),
    "checkout.session.completed": ("checkout.session", "paid"),
    "charge.succeeded": ("charge", "succeeded"),
}


def validate_stripe_event_object(
    event: dict[str, Any], provider_object: dict[str, Any]
) -> dict[str, str]:
    """Validate event/object identity and a provider-specific settled state.

    The returned result is evidence metadata only; it does not book revenue,
    credit a wallet, or complete an inbox lease.
    """
    if not isinstance(event, dict) or not isinstance(provider_object, dict):
        raise StripeReconciliationError("Event and provider object must be mappings")
    event_id = event.get("id")
    event_type = event.get("type")
    if not isinstance(event_id, str) or not event_id.startswith("evt_"):
        raise StripeReconciliationError("A valid Stripe event ID is required")
    if not isinstance(event_type, str):
        raise StripeReconciliationError("Unsupported Stripe event type for settlement reconciliation")
    rule = _EVENT_RULES.get(event_type)
    if rule is None:
        raise StripeReconciliationError(
            "Unsupported Stripe event type for settlement reconciliation"
        )
    expected_object_type, expected_status = rule
    data = event.get("data")
    event_object = data.get("object") if isinstance(data, dict) else None
    event_object_id = event_object.get("id") if isinstance(event_object, dict) else None
    if not isinstance(event_object_id, str) or not event_object_id:
        raise StripeReconciliationError("Webhook event does not identify a provider object")
    if provider_object.get("id") != event_object_id:
        raise StripeReconciliationError("Fetched Stripe object ID does not match the webhook event")
    if provider_object.get("object") != expected_object_type:
        raise StripeReconciliationError("Fetched Stripe object type does not match the event type")

    if event_type == "payment_intent.succeeded":
        settled = provider_object.get("status") == expected_status
    elif event_type == "invoice.paid":
        settled = provider_object.get("status") == expected_status and provider_object.get("paid") is True
    elif event_type == "checkout.session.completed":
        settled = (
            provider_object.get("status") == "complete"
            and provider_object.get("payment_status") == "paid"
        )
    else:
        # Stripe Charge objects expose paid/captured booleans; they do not
        # provide the same status field used by PaymentIntent and Invoice.
        settled = (
            provider_object.get("paid") is True
            and provider_object.get("captured") is True
        )
    if not settled:
        raise StripeReconciliationError(
            "Fetched Stripe object does not prove the required settled state"
        )

    return {
        "event_id": event_id,
        "event_type": event_type,
        "provider_object_id": event_object_id,
        "provider_object_type": expected_object_type,
        "verified_state": expected_status,
    }
