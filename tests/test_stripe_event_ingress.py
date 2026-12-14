"""Tests for authenticated, durable Stripe event ingestion."""
import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
import os
from pathlib import Path

from stripe_event_ingress import (
    StripeEventFormatError,
    store_verified_stripe_event,
)


class StripeEventInboxTests(unittest.TestCase):
    def _signed(self, event, secret="whsec_test", timestamp=1_700_000_000):
        body = json.dumps(event, separators=(",", ":")).encode()
        signed = str(timestamp).encode() + b"." + body
        digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        return body, f"t={timestamp},v1={digest}"

    def test_authenticates_then_persists_pending_event(self):
        event = {"id": "evt_123", "type": "payment_intent.succeeded", "data": {"object": {"id": "pi_1"}}}
        body, header = self._signed(event)
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            result = store_verified_stripe_event(body, header, "whsec_test", db, now=1_700_000_000)
            self.assertTrue(result.inserted)
            if os.name == "posix":
                self.assertEqual(Path(db).stat().st_mode & 0o777, 0o600)
            self.assertEqual(result.status, "pending")
            with sqlite3.connect(db) as connection:
                row = connection.execute(
                    "SELECT event_type, status, payload_json FROM stripe_event_inbox WHERE event_id = ?",
                    ("evt_123",),
                ).fetchone()
            self.assertEqual(row[0:2], ("payment_intent.succeeded", "pending"))
            self.assertEqual(json.loads(row[2]), event)

    def test_duplicate_delivery_is_idempotent_and_keeps_pending_record(self):
        body, header = self._signed({"id": "evt_123", "type": "invoice.paid"})
        with tempfile.TemporaryDirectory() as directory:
            db = str(Path(directory) / "inbox.sqlite3")
            first = store_verified_stripe_event(body, header, "whsec_test", db, now=1_700_000_000)
            second = store_verified_stripe_event(body, header, "whsec_test", db, now=1_700_000_000)
            self.assertTrue(first.inserted)
            self.assertFalse(second.inserted)
            self.assertEqual(second.status, "pending")

    def test_rejects_bad_signature_before_json_parsing(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "signature"):
                store_verified_stripe_event(b"not-json", "t=1700000000,v1=" + "0" * 64,
                                            "whsec_test", str(Path(directory) / "inbox.db"),
                                            now=1_700_000_000)

    def test_rejects_authenticated_invalid_event_envelope(self):
        body, header = self._signed(["not", "an", "event"])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(StripeEventFormatError):
                store_verified_stripe_event(body, header, "whsec_test",
                                            str(Path(directory) / "inbox.db"),
                                            now=1_700_000_000)


if __name__ == "__main__":
    unittest.main()


    def test_rejects_symlink_database_target(self):
        if os.name != "posix":
            self.skipTest("POSIX symlink semantics required")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target.sqlite3"
            target.write_bytes(b"")
            link = Path(directory) / "inbox.sqlite3"
            link.symlink_to(target)
            body, header = self._signed({"id": "evt_symlink", "type": "invoice.paid"})
            with self.assertRaisesRegex(ValueError, "regular file"):
                store_verified_stripe_event(body, header, "whsec_test", str(link), now=1_700_000_000)
