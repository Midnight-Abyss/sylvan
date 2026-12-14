"""Minimal, read-only Stripe API client for authoritative event reconciliation.

The client fixes the API origin, disables redirects, uses the platform TLS
trust store, bounds response size, and never exposes credentials in exceptions.
It intentionally exposes object retrieval only; no financial write endpoints
are implemented.
"""
from __future__ import annotations

import json
import re
import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any


_OBJECT_PATHS = {
    "checkout.session": "checkout/sessions",
    "payment_intent": "payment_intents",
    "charge": "charges",
}
_OBJECT_ID = re.compile(r"^[A-Za-z0-9_]{1,128}$")
_MAX_RESPONSE_BYTES = 1_048_576


class StripeAPIError(RuntimeError):
    """Sanitized Stripe API retrieval failure."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class StripeAPIClient:
    """Read-only Stripe object retrieval using a test or live secret key."""

    def __init__(self, secret_key: str, *, timeout: float = 5.0, opener: Any = None):
        if not isinstance(secret_key, str) or not (
            secret_key.startswith("sk_test_") or secret_key.startswith("sk_live_")
        ):
            raise ValueError("A Stripe test or live secret API key is required")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 30:
            raise ValueError("Stripe API timeout must be between 0 and 30 seconds")
        self._secret_key = secret_key
        self._livemode = secret_key.startswith("sk_live_")
        self._timeout = float(timeout)
        self._opener = opener or urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            _NoRedirect(),
        )

    def retrieve_object(self, object_type: str, object_id: str) -> Mapping:
        """Fetch one Stripe object; this method performs no mutations."""
        base_path = _OBJECT_PATHS.get(object_type)
        if base_path is None:
            raise ValueError("Unsupported Stripe object type")
        if not isinstance(object_id, str) or _OBJECT_ID.fullmatch(object_id) is None:
            raise ValueError("Invalid Stripe object identifier")

        url = f"https://api.stripe.com/v1/{base_path}/{object_id}"
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self._secret_key}",
                "Accept": "application/json",
                "User-Agent": "Sylvan-Stripe-Reconciliation/1.0",
            },
            method="GET",
        )
        try:
            response = self._opener.open(request, timeout=self._timeout)
            with response:
                status = getattr(response, "status", response.getcode())
                if status != 200:
                    raise StripeAPIError(f"Stripe API returned HTTP {status}")
                payload = response.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise StripeAPIError(f"Stripe API returned HTTP {exc.code}") from None
        except StripeAPIError:
            raise
        except Exception as exc:
            raise StripeAPIError(f"Stripe API retrieval failed ({type(exc).__name__})") from None

        if len(payload) > _MAX_RESPONSE_BYTES:
            raise StripeAPIError("Stripe API response exceeded the configured size limit")
        try:
            result = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise StripeAPIError("Stripe API returned invalid JSON") from None
        if not isinstance(result, dict):
            raise StripeAPIError("Stripe API response is not an object")
        if result.get("id") != object_id or result.get("object") != object_type:
            raise StripeAPIError("Stripe API object identity does not match the request")
        if not isinstance(result.get("livemode"), bool) or result["livemode"] is not self._livemode:
            raise StripeAPIError("Stripe API object mode does not match the configured key")
        return result
