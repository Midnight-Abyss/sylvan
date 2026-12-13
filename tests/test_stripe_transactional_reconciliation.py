"""Tests for atomic Stripe reconciliation evidence and inbox completion."""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from stripe_event_ingress import store_verified_stripe_event
from stripe_event_worker import (
    claim_pending_stripe_events,
    persist_stripe_reconciliation_and_complete,
)
from stripe_provider import fetch_and_validate_stripe_event_object


class StripeTransactionalReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.temp.name) / "inbox.sqlite3")
        self.event = {
            "id": "evt_atomic_1",
            "type": "payment_intent.succeeded",
            "data": {"object": {"id": "pi_atomic_1"}},
        }
        body = json.dumps(self.event, separators=(",", ":")).encode()
        timestamp = 1_700_000_000
        signed = str(timestamp).encode() + b"." + body
        signature = hmac.new(b"whsec_test", signed, hashlib.sha256).hexdigest()
        store_verified_stripe_event(
            body, f"t={timestamp},v1={signature}", "whsec_test",
            self.db, now=timestamp,
        )
        claimed = claim_pending_stripe_events(
            self.db, "worker-atomic", now=2_000, lease_seconds=30,
        )
        self.assertEqual(len(claimed), 1)
        self.claim = claimed[0]
        provider_object = {
            "id": "pi_atomic_1", "object": "payment_intent",
            "status": "succeeded",
        }
        resource = SimpleNamespace(retrieve=Mock(return_value=provider_object))
        client = SimpleNamespace(v1=SimpleNamespace(payment_intents=resource))
        self.evidence = fetch_and_validate_stripe_event_object(self.event, client)

    def tearDown(self):
        self.temp.cleanup()

    def _rows(self):
        with sqlite3.connect(self.db) as connection:
            inbox = connection.execute(
                "SELECT status, lease_owner, lease_until FROM stripe_event_inbox WHERE event_id = ?",
                (self.event["id"],),
            ).fetchone()
            evidence = connection.execute(
                "SELECT event_type, provider_object_id, provider_object_type, "
                "verified_state, provider_object_sha256 FROM stripe_reconciliation_evidence "
                "WHERE event_id = ?",
                (self.event["id"],),
            ).fetchone() if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stripe_reconciliation_evidence'"
            ).fetchone() else None
        return inbox, evidence

    def test_persists_evidence_and_completes_in_one_transition(self):
        self.assertEqual(len(self.evidence["provider_object_sha256"]), 64)
        self.assertTrue(persist_stripe_reconciliation_and_complete(
            self.db, self.event["id"], self.claim.lease_owner,
            self.evidence, now=2_001,
        ))
        inbox, evidence = self._rows()
        self.assertEqual(inbox, ("processed", None, None))
        self.assertEqual(evidence[:4], (
            "payment_intent.succeeded", "pi_atomic_1", "payment_intent", "succeeded",
        ))
        self.assertEqual(evidence[4], self.evidence["provider_object_sha256"])

    def test_wrong_worker_cannot_persist_evidence(self):
        self.assertFalse(persist_stripe_reconciliation_and_complete(
            self.db, self.event["id"], "worker-other", self.evidence, now=2_001,
        ))
        inbox, evidence = self._rows()
        self.assertEqual(inbox[0], "processing")
        self.assertIsNone(evidence)

    def test_expired_lease_cannot_persist_evidence(self):
        self.assertFalse(persist_stripe_reconciliation_and_complete(
            self.db, self.event["id"], self.claim.lease_owner,
            self.evidence, now=self.claim.lease_until,
        ))
        inbox, evidence = self._rows()
        self.assertEqual(inbox[0], "processing")
        self.assertIsNone(evidence)

    def test_evidence_must_match_stored_event(self):
        altered = dict(self.evidence, provider_object_id="pi_other")
        with self.assertRaisesRegex(ValueError, "does not match"):
            persist_stripe_reconciliation_and_complete(
                self.db, self.event["id"], self.claim.lease_owner,
                altered, now=2_001,
            )
        inbox, evidence = self._rows()
        self.assertEqual(inbox[0], "processing")
        self.assertIsNone(evidence)

    def test_completion_failure_rolls_back_evidence_insert(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute(
                """
                CREATE TRIGGER reject_processed_transition
                BEFORE UPDATE OF status ON stripe_event_inbox
                WHEN NEW.status = 'processed'
                BEGIN
                    SELECT RAISE(ABORT, 'simulated completion failure');
                END
                """
            )
        with self.assertRaises(sqlite3.IntegrityError):
            persist_stripe_reconciliation_and_complete(
                self.db, self.event["id"], self.claim.lease_owner,
                self.evidence, now=2_001,
            )
        inbox, evidence = self._rows()
        self.assertEqual(inbox[0], "processing")
        self.assertIsNone(evidence)

    def test_rejects_malformed_digest_before_database_mutation(self):
        altered = dict(self.evidence, provider_object_sha256="not-a-digest")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            persist_stripe_reconciliation_and_complete(
                self.db, self.event["id"], self.claim.lease_owner,
                altered, now=2_001,
            )
        inbox, evidence = self._rows()
        self.assertEqual(inbox[0], "processing")
        self.assertIsNone(evidence)


if __name__ == "__main__":
    unittest.main()
