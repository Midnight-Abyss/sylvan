"""Tests for the read-only Stripe API reconciliation client."""
from __future__ import annotations

import io
import json
import unittest
from unittest.mock import Mock

from stripe_api_client import StripeAPIClient, StripeAPIError


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return False
    def read(self, limit=-1):
        return self.payload[:limit]
    def getcode(self):
        return self.status


class StripeAPIClientTests(unittest.TestCase):
    def test_retrieves_checkout_session_with_fixed_origin_and_get_only(self):
        payload = {
            "id": "cs_test_123",
            "object": "checkout.session",
            "livemode": False,
            "status": "complete",
            "payment_status": "paid",
            "amount_total": 2500,
            "currency": "usd",
        }
        opener = Mock()
        opener.open.return_value = FakeResponse(json.dumps(payload).encode())
        client = StripeAPIClient("sk_test_unit", opener=opener)
        result = client.retrieve_object("checkout.session", "cs_test_123")

        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.stripe.com/v1/checkout/sessions/cs_test_123")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer sk_test_unit")
        self.assertEqual(result, payload)

    def test_rejects_invalid_key_type_object_and_identifier(self):
        with self.assertRaises(ValueError):
            StripeAPIClient("whsec_not_an_api_key")
        client = StripeAPIClient("sk_test_unit", opener=Mock())
        with self.assertRaises(ValueError):
            client.retrieve_object("customer", "cus_1")
        with self.assertRaises(ValueError):
            client.retrieve_object("charge", "../external")

    def test_rejects_response_identity_and_mode_mismatch(self):
        opener = Mock()
        opener.open.return_value = FakeResponse(json.dumps({
            "id": "pi_other", "object": "payment_intent", "livemode": False
        }).encode())
        client = StripeAPIClient("sk_test_unit", opener=opener)
        with self.assertRaises(StripeAPIError):
            client.retrieve_object("payment_intent", "pi_expected")

        opener.open.return_value = FakeResponse(json.dumps({
            "id": "pi_expected", "object": "payment_intent", "livemode": True
        }).encode())
        with self.assertRaises(StripeAPIError):
            client.retrieve_object("payment_intent", "pi_expected")

    def test_rejects_oversized_and_invalid_json_responses(self):
        opener = Mock()
        opener.open.return_value = FakeResponse(b"x" * (1_048_576 + 1))
        client = StripeAPIClient("sk_test_unit", opener=opener)
        with self.assertRaises(StripeAPIError):
            client.retrieve_object("charge", "ch_test")

        opener.open.return_value = FakeResponse(b"not-json")
        with self.assertRaises(StripeAPIError):
            client.retrieve_object("charge", "ch_test")


if __name__ == "__main__":
    unittest.main()
