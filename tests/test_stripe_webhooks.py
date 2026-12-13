"""Tests for signed Stripe webhook verification and replay claims."""
import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path

from stripe_webhooks import (
    WebhookVerificationError,
    claim_webhook_event_once,
    verify_stripe_signature,
)


class StripeWebhookVerificationTests(unittest.TestCase):
    def _header(self, payload, secret, timestamp):
        signed = str(timestamp).encode() + b"." + payload
        digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        return f"t={timestamp},v1={digest}"

    def test_accepts_valid_raw_body_signature(self):
        payload = b'{"id":"evt_123","type":"payment_intent.succeeded"}'
        header = self._header(payload, "whsec_test", 1_700_000_000)
        self.assertEqual(
            verify_stripe_signature(payload, header, "whsec_test", now=1_700_000_000),
            1_700_000_000,
        )

    def test_rejects_modified_body_and_wrong_secret(self):
        payload = b'{"id":"evt_123"}'
        header = self._header(payload, "whsec_test", 1_700_000_000)
        with self.assertRaisesRegex(WebhookVerificationError, "verification failed"):
            verify_stripe_signature(payload + b" ", header, "whsec_test", now=1_700_000_000)
        with self.assertRaisesRegex(WebhookVerificationError, "verification failed"):
            verify_stripe_signature(payload, header, "wrong_secret", now=1_700_000_000)

    def test_rejects_stale_future_and_malformed_headers(self):
        payload = b"{}"
        for timestamp in (1_699_999_000, 1_700_001_000):
            header = self._header(payload, "whsec_test", timestamp)
            with self.subTest(timestamp=timestamp), self.assertRaises(WebhookVerificationError):
                verify_stripe_signature(payload, header, "whsec_test", now=1_700_000_000)
        for header in ("", "t=1", "t=abc,v1=bad", "t=1,t=1,v1=" + "a" * 64):
            with self.subTest(header=header), self.assertRaises(WebhookVerificationError):
                verify_stripe_signature(payload, header, "whsec_test", now=1)

    def test_accepts_any_valid_v1_during_secret_rotation(self):
        payload = b"{}"
        valid = self._header(payload, "whsec_test", 1_700_000_000).split(",", 1)[1]
        header = f"t=1700000000,v1={'0' * 64},{valid}"
        self.assertEqual(
            verify_stripe_signature(payload, header, "whsec_test", now=1_700_000_000),
            1_700_000_000,
        )

    def test_requires_raw_bytes_and_bounded_tolerance(self):
        with self.assertRaises(WebhookVerificationError):
            verify_stripe_signature("{}", "t=1,v1=" + "0" * 64, "secret", now=1)
        with self.assertRaises(WebhookVerificationError):
            verify_stripe_signature(b"{}", "t=1,v1=" + "0" * 64, "secret", now=1, tolerance_seconds=0)


class StripeWebhookReplayTests(unittest.TestCase):
    def test_event_can_be_claimed_only_once_across_connections(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "events.sqlite3")
            self.assertTrue(claim_webhook_event_once("evt_123", database))
            self.assertFalse(claim_webhook_event_once("evt_123", database))
            self.assertTrue(claim_webhook_event_once("evt_456", database))

    def test_rejects_invalid_event_ids_and_database_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "events.sqlite3")
            for event_id in ("", "../evt", "evt\n123", "x" * 257):
                with self.subTest(event_id=event_id), self.assertRaises(ValueError):
                    claim_webhook_event_once(event_id, database)
            with self.assertRaises(ValueError):
                claim_webhook_event_once("evt_123", "")


if __name__ == "__main__":
    unittest.main()
