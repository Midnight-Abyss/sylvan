"""Tests for authenticated Stripe provider-object retrieval boundary."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from stripe_provider import (
    StripeProviderRetrievalError,
    fetch_and_validate_stripe_event_object,
)


def _client(resource_name, response):
    retrieve = Mock(return_value=response)
    resource = SimpleNamespace(retrieve=retrieve)
    if resource_name == "checkout.sessions":
        v1 = SimpleNamespace(checkout=SimpleNamespace(sessions=resource))
    else:
        v1 = SimpleNamespace(**{resource_name: resource})
    return SimpleNamespace(v1=v1), retrieve


class StripeProviderRetrievalTests(unittest.TestCase):
    def test_fetches_exact_event_object_for_each_supported_resource(self):
        fixtures = [
            ("payment_intent.succeeded", "payment_intents", "pi_1",
             {"id": "pi_1", "object": "payment_intent", "status": "succeeded"}),
            ("invoice.paid", "invoices", "in_1",
             {"id": "in_1", "object": "invoice", "status": "paid", "paid": True}),
            ("checkout.session.completed", "checkout.sessions", "cs_1",
             {"id": "cs_1", "object": "checkout.session", "status": "complete", "payment_status": "paid"}),
            ("charge.succeeded", "charges", "ch_1",
             {"id": "ch_1", "object": "charge", "paid": True, "captured": True}),
        ]
        for event_type, resource_name, object_id, provider_object in fixtures:
            with self.subTest(event_type=event_type):
                event = {"id": "evt_123", "type": event_type, "data": {"object": {"id": object_id}}}
                client, retrieve = _client(resource_name, provider_object)
                result = fetch_and_validate_stripe_event_object(event, client)
                retrieve.assert_called_once_with(object_id)
                self.assertEqual(result["event_id"], "evt_123")
                self.assertEqual(result["provider_object_id"], object_id)

    def test_rejects_mismatched_provider_object_after_fetch(self):
        event = {
            "id": "evt_123",
            "type": "payment_intent.succeeded",
            "data": {"object": {"id": "pi_expected"}},
        }
        client, _ = _client(
            "payment_intents",
            {"id": "pi_other", "object": "payment_intent", "status": "succeeded"},
        )
        with self.assertRaisesRegex(StripeProviderRetrievalError, "failed event reconciliation"):
            fetch_and_validate_stripe_event_object(event, client)

    def test_rejects_unsupported_event_before_network_call(self):
        retrieve = Mock()
        client = SimpleNamespace(v1=SimpleNamespace(payment_intents=SimpleNamespace(retrieve=retrieve)))
        with self.assertRaisesRegex(StripeProviderRetrievalError, "Unsupported event"):
            fetch_and_validate_stripe_event_object(
                {"id": "evt_123", "type": "customer.created", "data": {"object": {"id": "cus_1"}}},
                client,
            )
        retrieve.assert_not_called()

    def test_rejects_non_string_event_type_without_network_call(self):
        retrieve = Mock()
        client = SimpleNamespace(v1=SimpleNamespace(payment_intents=SimpleNamespace(retrieve=retrieve)))
        event = {"id": "evt_123", "type": [], "data": {"object": {"id": "pi_1"}}}
        with self.assertRaisesRegex(StripeProviderRetrievalError, "Unsupported event"):
            fetch_and_validate_stripe_event_object(event, client)
        retrieve.assert_not_called()

    def test_wraps_provider_api_failure_without_exposing_provider_exception(self):
        event = {
            "id": "evt_123",
            "type": "payment_intent.succeeded",
            "data": {"object": {"id": "pi_1"}},
        }
        retrieve = Mock(side_effect=RuntimeError("sensitive provider response"))
        client = SimpleNamespace(v1=SimpleNamespace(payment_intents=SimpleNamespace(retrieve=retrieve)))
        with self.assertRaisesRegex(StripeProviderRetrievalError, "retrieval failed") as error:
            fetch_and_validate_stripe_event_object(event, client)
        self.assertNotIn("sensitive provider response", str(error.exception))


if __name__ == "__main__":
    unittest.main()
