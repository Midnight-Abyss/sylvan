"""Tests for the framework-neutral Stripe webhook HTTP handler."""
import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stripe_webhook_handler import handle_stripe_webhook


class StripeWebhookHandlerTests(unittest.TestCase):
    def _request(self, event, secret="whsec_test", timestamp=1_700_000_000):
        body = json.dumps(event, separators=(",", ":")).encode()
        signed = str(timestamp).encode() + b"." + body
        digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        return body, f"t={timestamp},v1={digest}"

    def test_accepts_and_deduplicates_authenticated_delivery(self):
        event = {"id": "evt_handler_1", "type": "checkout.session.completed", "data": {"object": {}}}
        body, signature = self._request(event)
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            with patch("stripe_webhooks.time.time", return_value=1_700_000_000):
                first = handle_stripe_webhook(body, signature, "whsec_test", db)
                second = handle_stripe_webhook(body, signature, "whsec_test", db)
        self.assertEqual(first[0], 200)
        self.assertFalse(first[1]["duplicate"])
        self.assertEqual(second[0], 200)
        self.assertTrue(second[1]["duplicate"])
        self.assertEqual(second[1]["status"], "pending")

    def test_rejects_invalid_signature_without_persisting(self):
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            response = handle_stripe_webhook(b'{"id":"evt_bad","type":"invoice.paid"}',
                                             "t=1700000000,v1=" + "0" * 64,
                                             "whsec_test", db)
            self.assertEqual(response[0], 400)
            self.assertFalse(Path(db).exists())

    def test_reports_storage_failure_as_retryable(self):
        body, signature = self._request({"id": "evt_db", "type": "invoice.paid"})
        with patch("stripe_webhooks.time.time", return_value=1_700_000_000), \
             patch("stripe_event_ingress.sqlite3.connect", side_effect=OSError("disk unavailable")):
            response = handle_stripe_webhook(body, signature, "whsec_test", "/unavailable/inbox.sqlite3")
        self.assertEqual(response[0], 503)


if __name__ == "__main__":
    unittest.main()
