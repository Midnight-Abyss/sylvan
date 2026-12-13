"""Authenticated Stripe API retrieval before webhook-object reconciliation.

The caller supplies an already-authenticated StripeClient. This adapter fetches
only the object referenced by the authenticated webhook event and validates
its current provider state. It returns metadata plus a digest of the fetched
object; it does not complete inbox leases or mutate money.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from stripe_reconciliation import (
    StripeReconciliationError,
    validate_stripe_event_object,
)


class StripeProviderRetrievalError(RuntimeError):
    """Raised when an authenticated Stripe object cannot be retrieved safely."""


_EVENT_RESOURCES = {
    "payment_intent.succeeded": ("payment_intents",),
    "invoice.paid": ("invoices",),
    "checkout.session.completed": ("checkout", "sessions"),
    "charge.succeeded": ("charges",),
}


def fetch_and_validate_stripe_event_object(
    event: dict[str, Any],
    stripe_client: Any,
) -> dict[str, str]:
    """Fetch and validate a provider object, returning a stable object digest.

    Expected client interface is the official Stripe Python SDK StripeClient:
    client.v1.<resource>.retrieve(object_id). The Stripe secret must be supplied
    when constructing the client by the caller, not embedded in this module.
    """
    if not isinstance(event, dict):
        raise StripeProviderRetrievalError("Stripe event must be a mapping")
    event_type = event.get("type")
    if not isinstance(event_type, str):
        raise StripeProviderRetrievalError("Unsupported event or missing provider object ID")
    resource_path = _EVENT_RESOURCES.get(event_type)
    data = event.get("data")
    event_object = data.get("object") if isinstance(data, dict) else None
    object_id = event_object.get("id") if isinstance(event_object, dict) else None
    if resource_path is None or not isinstance(object_id, str) or not object_id:
        raise StripeProviderRetrievalError("Unsupported event or missing provider object ID")

    try:
        resource: Any = stripe_client.v1
        for component in resource_path:
            resource = getattr(resource, component)
        provider_object = resource.retrieve(object_id)
    except Exception as exc:
        raise StripeProviderRetrievalError("Authenticated Stripe object retrieval failed") from exc

    if hasattr(provider_object, "to_dict_recursive"):
        provider_object = provider_object.to_dict_recursive()
    elif isinstance(provider_object, Mapping):
        provider_object = dict(provider_object)
    else:
        raise StripeProviderRetrievalError("Stripe SDK returned an unsupported object representation")
    if not isinstance(provider_object, dict):
        raise StripeProviderRetrievalError("Stripe SDK returned an unsupported object representation")

    try:
        canonical_object = json.dumps(
            provider_object, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise StripeProviderRetrievalError(
            "Stripe object cannot be represented for evidence hashing"
        ) from exc

    try:
        evidence = validate_stripe_event_object(event, provider_object)
    except StripeReconciliationError as exc:
        raise StripeProviderRetrievalError("Fetched Stripe object failed event reconciliation") from exc
    evidence["provider_object_sha256"] = hashlib.sha256(canonical_object).hexdigest()
    return evidence
