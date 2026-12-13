import json
import unittest

from stripe_queue_envelope import (
    create_stripe_queue_envelope,
    parse_stripe_queue_envelope,
)


class StripeQueueEnvelopeTests(unittest.TestCase):
    def setUp(self):
        self.values = {
            "event_id": "evt_1234567890",
            "event_type": "payment_intent.succeeded",
            "inbox_id": "stripe-inbox-123456",
            "queued_at": "2026-12-14T10:00:00+00:00",
        }

    def test_envelope_contains_only_durable_inbox_reference(self):
        envelope = create_stripe_queue_envelope(**self.values)
        self.assertEqual(envelope["type"], "stripe.inbox.process")
        self.assertEqual(envelope["idempotency_key"], "stripe:evt_1234567890")
        self.assertNotIn("customer", envelope)
        self.assertNotIn("payment_method", envelope)
        self.assertEqual(parse_stripe_queue_envelope(json.dumps(envelope)), envelope)

    def test_invalid_identifiers_and_naive_timestamps_are_rejected(self):
        for field, value in [
            ("event_id", "not-an-event"),
            ("event_type", " "),
            ("inbox_id", "../outside"),
            ("queued_at", "2026-12-14T10:00:00"),
        ]:
            candidate = dict(self.values)
            candidate[field] = value
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    create_stripe_queue_envelope(**candidate)

    def test_unknown_envelope_version_is_rejected(self):
        envelope = create_stripe_queue_envelope(**self.values)
        envelope["version"] = 2
        with self.assertRaises(ValueError):
            parse_stripe_queue_envelope(envelope)


if __name__ == "__main__":
    unittest.main()
